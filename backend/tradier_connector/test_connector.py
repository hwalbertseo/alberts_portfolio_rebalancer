from connector import TradierConnector

tc = TradierConnector()

# print(tc.get_quotes(["TTWO"]))
# print(tc.get_profile())
# print(tc.get_balances())
print(tc.get_positions())
# print(tc.get_historical_quotes(["TTWO"], time_period = ["2026-01-10"]))