"""同程旅行机票：m.ly.com H5 + 手机UA + XHR 拦截

同程旅行（17u / ly.com）与智行同源，价格与携程/飞猪存在差异。
H5 入口为 m.ly.com 机票预订页 book1，列表通过 XHR 异步加载。

首跑请保持 debug=true，解析不到价格会把所有捕获的 XHR dump 到
debug/tongcheng_xhr_<date>.txt，据此再精确化字段解析。
"""
import os
import json
import urllib.parse
from typing import List

from core.models import FlightPrice
from .base import BaseCrawler


class TongchengCrawler(BaseCrawler):
    name = "tongcheng"
    use_mobile = True

    # 同程旅行 H5 机票单程预订页（用户提供的真实入口）
    URL_TPL = (
        "https://m.ly.com/ft/touch/book1"
        "?date={date}&childticket=0,0&an=1&cn=0&baby=0"
        "&fromCity={from_name}&toCity={to_name}"
        "&fromcitycode={from_city}&fromCode={from_city}"
        "&tocitycode={to_city}&toCode={to_city}"
        "&acn={to_name}&dcn={from_name}"
        "&refId=&cabin=0&platcode=518&direct=0&thirdMemberId="
        "&fPassType=&nametype=0,0&frompage=HOME&outrefid="
    )

    # 同程机票真实列表接口（book1/flights）。connection/flights 是中转，单列即可
    XHR_KEYS = [
        "flightbffv2/book1/flights",
    ]

    CITY_NAME = {
        "SZX": "深圳", "KMG": "昆明", "PEK": "北京", "BJS": "北京",
        "SHA": "上海", "PVG": "上海", "CAN": "广州", "HGH": "杭州",
        "CTU": "成都", "SIA": "西安", "CKG": "重庆", "NKG": "南京",
        "WUH": "武汉", "CSX": "长沙", "XMN": "厦门", "SYX": "三亚",
        "HAK": "海口", "LJG": "丽江", "DLU": "大理", "JHG": "西双版纳",
        "DIG": "香格里拉", "TCZ": "腾冲", "WNZ": "温州",
    }

    def login_url(self) -> str:
        return "https://m.ly.com/member/login.html"

    def fetch(self, from_city: str, to_city: str, dates: List[str]) -> List[FlightPrice]:
        results: List[FlightPrice] = []
        with self.browser() as ctx:
            page = self.new_page(ctx)
            for date in dates:
                fc, tc = from_city.upper(), to_city.upper()
                url = self.URL_TPL.format(
                    from_city=fc,
                    to_city=tc,
                    from_name=urllib.parse.quote(self.CITY_NAME.get(fc, from_city)),
                    to_name=urllib.parse.quote(self.CITY_NAME.get(tc, to_city)),
                    date=date,
                )
                self.logger.info("[tongcheng] GET %s", url)
                captured = self.attach_xhr_collector(page, self.XHR_KEYS)
                try:
                    page.goto(url, wait_until="domcontentloaded")
                    page.wait_for_timeout(8000)
                    for _ in range(4):
                        try:
                            page.mouse.wheel(0, 2000)
                        except Exception:
                            pass
                        page.wait_for_timeout(1200)

                    quotes = self._quotes(captured, fc, tc, date)
                    self._dump_xhr(captured, f"tongcheng_xhr_{date}")
                    if quotes:
                        results.extend(quotes)
                        self.logger.info("[tongcheng] %s 最低价 ¥%.0f", date, quotes[0].price)
                        if len(quotes) == 1:
                            self.logger.info("[tongcheng] %s 未核实到免费托运报价", date)
                    else:
                        self.logger.warning("[tongcheng] %s 未解析到价格", date)
                        self._debug_snapshot(page, f"nopx_{date}")
                except Exception as e:
                    self.logger.exception("[tongcheng] %s 抓取异常: %s", date, e)
                self._sleep()
        return results

    @staticmethod
    def _filters(data, label):
        # 使用当次同程筛选菜单的分组和选项编码，不能只看航司或行李数字。
        return {
            (str(group["ft"]), str(item["fc"]))
            for key in ("fs", "cfs")
            for group in data.get(key) or []
            if isinstance(group, dict) and group.get("ft") is not None
            for item in group.get("fis") or []
            if isinstance(item, dict) and item.get("fd") == label and item.get("fc") is not None
        }

    @staticmethod
    def _price(value):
        try:
            price = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return price if 100 <= price <= 50000 else None

    @staticmethod
    def _adult_kg(policy):
        # 同程页面的成人行李规则：brs 中 al 为公斤数，cn 为件数限制。
        for rule in policy.get("brs") or []:
            if not isinstance(rule, dict) or str(rule.get("bpt")) != "0":
                continue
            if str(rule.get("cn")) == "0":
                continue
            weight = str(rule.get("al", ""))
            if weight.isdecimal() and 0 < int(weight) <= 100:
                return int(weight)
        return 0

    @classmethod
    def _quotes(cls, captured, fc, tc, date):
        # 只处理本航线当日列表，排除价格日历及翻页后迟到的响应。
        for response in reversed(captured):
            try:
                obj = json.loads(response.get("text", ""))
            except (TypeError, ValueError):
                continue
            data = obj.get("data") if isinstance(obj, dict) else None
            if not isinstance(data, dict) or (data.get("d"), data.get("a"), data.get("dd")) != (fc, tc, date):
                continue
            bag_flags = cls._filters(data, "含免费托运行李")
            in_stock = cls._filters(data, "只看有票")
            lowest = cls._price(data.get("lp"))
            checked = None
            for flight in data.get("fl") or []:
                if not isinstance(flight, dict):
                    continue
                for policy in flight.get("lps") or []:
                    if not isinstance(policy, dict):
                        continue
                    price = cls._price(policy.get("atp"))
                    if price is None:
                        continue
                    flags = {
                        (str(g.get("ft")), str(code))
                        for g in policy.get("fs") or [] if isinstance(g, dict)
                        for code in g.get("fcs") or []
                    }
                    if in_stock and flags and not in_stock.intersection(flags):
                        continue
                    lowest = min(lowest, price) if lowest is not None else price
                    if not bag_flags.intersection(flags):
                        continue
                    kg = cls._adult_kg(policy)
                    if not kg or not flight.get("fn"):
                        continue
                    if checked is None or (price, -kg) < (checked.price, -checked.checked_kg):
                        checked = FlightPrice(
                            cls.name, fc, tc, date, price, checked_kg=kg,
                            airline=flight.get("asn", ""), flight_no=flight["fn"],
                            depart_time=flight.get("dst", ""), arrive_time=flight.get("ast", ""),
                        )
            if lowest is not None:
                quotes = [FlightPrice(cls.name, fc, tc, date, lowest)]
                if checked:
                    quotes.append(checked)
                return quotes
        return []

    def _dump_xhr(self, captured: list, tag: str):
        if not self.debug or not captured:
            return
        os.makedirs(self.debug_dir, exist_ok=True)
        path = os.path.join(self.debug_dir, tag + ".txt")
        try:
            with open(path, "w", encoding="utf-8") as f:
                for i, item in enumerate(captured):
                    f.write(f"\n----- [{i}] {item['url']} -----\n")
                    f.write((item.get("text") or "")[:200000])
                    f.write("\n")
            self.logger.info("[tongcheng] 已保存 XHR: %s", path)
        except Exception:
            pass
