# market-data

日本株・米国株・米国ETF・ドル円・暗号資産の日次価格を取得する個人向けPythonライブラリです。Pythonから使うほか、CLIからJSONを出力できます。口座情報や保有数量は不要です。

## インストール

Python 3.11以上とGitを用意してください。

```sh
python -m pip install "git+https://github.com/49601000/market-data.git"
```

## 使い方

```python
from market_data import get_price, get_history, get_dividends, snapshot

quote = get_price("7203")
print(quote["date"], quote["price"], quote["currency"], quote["stale"])

bars = get_history("SPY", period="1y")
payments = get_dividends("SPY")
data = snapshot(["7203.T", "SPY", "USD/JPY", "BTC-JPY"])
```

```sh
python -m market_data 7203 SPY USD/JPY BTC-JPY
```

- 日本株は証券コードまたは `7203.T` 形式。英字入り4桁コードにも対応します。
- 米国株・ETFはティッカーを指定。ドル円の出力キーは `JPY=X` で、1米ドルあたりの円です。
- 暗号資産は `BTC-JPY` または `BTC-USD` のように通貨を明記してください。裸の英字は米国株扱いです。
- 前回値を更新する際は、対象が `quotes` にあり、`stale` が false で、通貨と基準日が妥当な場合だけ採用してください。失敗した銘柄は `errors` に分けます。
- 価格は直近の終了済み日足を対象とし、時刻や欠測状況によって前々日以前の値が返る場合があります。速報性や取引所公式値との一致を保証しません。
- 取得には yfinance を使用します。利用時はデータ提供元の条件をご確認ください。取得したデータ、認証情報や個人設定を公開リポジトリに含めないでください。

[仕様とJSON](docs/SPECIFICATION.md) ・ [進捗](docs/ROADMAP.md) ・ [開発時の指示](AGENTS.md)
