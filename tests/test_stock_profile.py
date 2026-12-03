"""个股基本信息服务测试：腾讯行情解析、F10 分红解析、东财补充字段、聚合口径。"""

from __future__ import annotations

import unittest

from fundamental.services.stock_profile import (
    build_stock_profile,
    parse_dividend_plan,
    parse_em_flags,
    parse_free_shares,
    parse_registration_by_rule,
    parse_tx_quote,
)


def _a_share_quote() -> str:
    """按索引构造 A 股行情，避免手写字符串偏移。"""
    f = [""] * 88
    values = {
        1: "贵州茅台", 2: "600519", 3: "1485.00", 4: "1481.78", 5: "1477.02",
        6: "29834", 30: "20261203161433", 31: "3.22", 32: "0.22",
        33: "1485.00", 34: "1466.00", 35: "1485.00/29834/4403979322",
        36: "29834", 37: "440398", 38: "0.24", 39: "22.59",
        41: "1485.00", 42: "1466.00", 43: "1.28", 44: "18563.71",
        45: "18563.71", 46: "6.84", 47: "1629.96", 48: "1333.60",
        49: "0.75", 51: "1476.14",
    }
    for i, v in values.items():
        f[i] = v
    return 'v_sh600519="' + "~".join(f) + '"'


_A_QUOTE = _a_share_quote()


class ParseTxQuoteTests(unittest.TestCase):
    def test_parses_a_share_core_fields(self) -> None:
        q = parse_tx_quote(_A_QUOTE)
        self.assertEqual(q["name"], "贵州茅台")
        self.assertEqual(q["price"], 1485.0)
        self.assertEqual(q["pe_ttm"], 22.59)
        self.assertEqual(q["pb"], 6.84)
        self.assertEqual(q["turnover_rate"], 0.24)
        self.assertEqual(q["amount_wan"], 440398.0)
        self.assertAlmostEqual(q["market_cap"], 18563.71 * 1e8)
        self.assertAlmostEqual(q["float_market_cap"], 18563.71 * 1e8)
        self.assertEqual(q["quote_time"], "2026-12-03T16:14:33")
        self.assertEqual(q["currency"], "CNY")

    def test_rejects_malformed_payload(self) -> None:
        with self.assertRaises(ValueError):
            parse_tx_quote("garbage")
        with self.assertRaises(ValueError):
            parse_tx_quote('v_sh600519="1~2~3"')

    def test_hk_currency_detected_by_field_count(self) -> None:
        fields = [""] * 78
        fields[1] = "腾讯控股"
        fields[2] = "00700"
        fields[3] = "341.800"
        fields[30] = "2026/12/03 16:08:26"
        fields[37] = "4625110465"
        fields[39] = "12.48"
        fields[45] = "31078.66"
        fields[46] = "TENCENT"
        q = parse_tx_quote('v_hk00700="' + "~".join(fields) + '"')
        self.assertEqual(q["currency"], "HKD")
        self.assertIsNone(q["pb"])  # 港股该位是公司名，不能当市净率
        self.assertEqual(q["amount_hkd"], 4625110465.0)
        self.assertIsNone(q["amount_wan"])


class DividendParseTests(unittest.TestCase):
    def test_extracts_latest_implemented_plan(self) -> None:
        rows = [
            {"ASSIGN_PROGRESS": "董事会预案", "IMPL_PLAN_PROFILE": "10派256元", "NOTICE_DATE": "2026-11-28"},
            {"ASSIGN_PROGRESS": "实施方案", "IMPL_PLAN_PROFILE": "10派280.2423元", "NOTICE_DATE": "2026-06-22"},
        ]
        value, date = parse_dividend_plan(rows)
        self.assertAlmostEqual(value, 280.2423)
        self.assertEqual(date, "2026-06-22")

    def test_no_implemented_plan(self) -> None:
        value, date = parse_dividend_plan([{"ASSIGN_PROGRESS": "董事会预案", "IMPL_PLAN_PROFILE": "10派100元"}])
        self.assertIsNone(value)
        self.assertIsNone(date)


class ProfileAggregationTests(unittest.TestCase):
    def test_all_expected_fields_present(self) -> None:
        data = build_stock_profile("600519.SH")
        self.assertTrue(data["available"])
        expected = {
            "股本", "市值", "市净率", "市盈率(TTM)", "每股收益", "流通股", "流通值",
            "自由流通股", "自由流通值", "市销率", "股息率", "是否注册制", "VIE架构",
            "净资产收益率(ROE)", "换手率", "成交额",
        }
        labels = {v["label"] for v in data["fields"].values()}
        self.assertTrue(expected.issubset(labels), expected - labels)
        self.assertIsNotNone(data["as_of"])

    def test_supplementary_fields_never_guessed(self) -> None:
        """自由流通股/注册制/VIE 必须为真实来源或 null，不得编造。"""
        data = build_stock_profile("600519.SH")
        fields = data["fields"]
        # 有值时必须带可追溯 source
        for key in ("free_float_shares", "is_registration_system"):
            v = fields[key]
            if v["value"] is not None:
                self.assertNotIn("暂无", v["source"])
        # VIE 若 push2 不可达则 null 且说明原因，不得是猜测的"是/否"
        vie = fields["vie_structure"]
        if vie["value"] is None:
            self.assertIn("—", vie["source"])


class EastmoneySupplementaryTests(unittest.TestCase):
    def test_parse_em_flags_yes_no_na(self) -> None:
        flags = parse_em_flags({"f294": 1, "f295": 0})
        self.assertEqual(flags["is_registration_system"], "是")
        self.assertEqual(flags["vie_structure"], "否")
        # -1 = 港股不适用
        flags = parse_em_flags({"f294": -1, "f295": -1})
        self.assertIsNone(flags["is_registration_system"])
        self.assertIsNone(flags["vie_structure"])

    def test_registration_rule_by_board_and_date(self) -> None:
        # 科创板全部注册制
        self.assertEqual(
            parse_registration_by_rule("688981.SH", "上交所科创板A股", "2020-07-16"), "是"
        )
        # 创业板 2020-08-24 前后
        self.assertEqual(
            parse_registration_by_rule("300059.SZ", "深交所创业板A股", "2010-03-19"), "否"
        )
        self.assertEqual(
            parse_registration_by_rule("301001.SZ", "深交所创业板A股", "2022-01-01"), "是"
        )
        # 主板 2023-02-17 全面注册制
        self.assertEqual(
            parse_registration_by_rule("600519.SH", "上交所主板A股", "2001-08-27"), "否"
        )
        self.assertEqual(
            parse_registration_by_rule("603001.SH", "上交所主板A股", "2024-01-01"), "是"
        )
        # 港股不适用
        self.assertIsNone(parse_registration_by_rule("00700.HK", None, None))

    def test_parse_free_shares(self) -> None:
        parsed = parse_free_shares([{
            "SECURITY_CODE": "600519", "TRADE_DATE": "2026-12-03 00:00:00",
            "CLOSE_PRICE": 1485.0, "TOTAL_SHARES": 1250081601, "FREE_SHARES_A": 1250081601,
        }])
        self.assertEqual(parsed["free_float_shares"], 1250081601.0)
        self.assertEqual(parsed["trade_date"], "2026-12-03 00:00:00")
        self.assertEqual(parse_free_shares([]), {})

    def test_eps_derived_from_price_over_pe(self) -> None:
        data = build_stock_profile("600519.SH")
        eps = data["fields"]["eps"]["value"]
        price = data["price"]
        pe = data["fields"]["pe_ttm"]["value"]
        if price and pe and pe > 0:
            self.assertAlmostEqual(eps, price / pe, places=2)


if __name__ == "__main__":
    unittest.main()
