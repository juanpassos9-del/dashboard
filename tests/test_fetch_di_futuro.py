from datetime import date

from execution.fetch_di_futuro import contracts_for_sidebar


def test_contracts_for_sidebar_uses_all_returned_contracts():
    month_codes = "FGHJKMNQUVXZ"
    contracts = []
    for index in range(43):
        if index < 3:
            year, month = 2020, index + 1
        else:
            active_index = index - 3
            year = date.today().year + 2 + active_index // 12
            month = active_index % 12 + 1
        contracts.append({
            "symbol": f"DI1{month_codes[month - 1]}{year % 100:02d}",
            "price": 12.0 + index / 100,
            "maturity": f"{year}-{month:02d}-01",
        })
    payload = {"contracts": contracts, "principais": contracts[:6]}

    result = contracts_for_sidebar(payload)

    assert len(result) == 40
    assert result[0]["maturity_date"] == f"{date.today().year + 2}-01-01"
    assert result[-1]["maturity_date"] == f"{date.today().year + 5}-04-01"


def test_contracts_for_sidebar_falls_back_to_principal_rows():
    principals = [{"symbol": "DI1F27", "price": 13.6}]

    assert [row["symbol"] for row in contracts_for_sidebar({"contracts": [], "principais": principals})] == ["DI1F27"]
    assert contracts_for_sidebar(None) == []
