# 仕様 v0.1.0

## 目的と境界

複数の個人用アプリが共通の手順で日次相場を取得できるようにする。価格・日足・分配履歴とJSON化を扱う。残高、売買判定、税計算、国内投信の基準価額、時刻指定の自動実行、永続保存は呼び出し側や今後の対応範囲。

## 取得

- yfinance の history で auto_adjust=False、prepost=False を指定し Close を使う。配当による再調整を避ける。市場は入力形式に基づく区分で、米国株の取引日判定には共通で XNYS、日本株は XTKS のカレンダーを使う。
- 取引終了から20分後にその日の日足を候補にする。短縮取引・休場はカレンダーに従う。前回値はひとつ前の有効な観測値。欠測があれば日付が飛ぶ。
- ドル円は配信元の現地日付、暗号資産はUTCで日付が変わって20分後まで待つ。ドル円の期待日は前平日を目安とするため、祝日などは遅延表示になる場合がある。
- 暗号資産の最新日足に欠測がある場合、get_price は対象日のUTC 0〜23時の毎時の終値が全件有効なら23時台の終値を採用する。時間足による補完を行うのは最新価格のみ。get_history は日足のみ。
- get_history は現地基準日をインデックスとする DataFrame のコピー。get_dividends は取得元の日付 date、1単位あたりの金額 amount、通貨 currency の履歴。将来予想や口座への入金額は含まない。配当列がない場合は例外。どちらも期間は 5d、1mo、3mo、6mo、1y、2y、5y を指定でき、既定は1y。
- 通信失敗・空データは1秒後に1回再試行。同一プロセス内の成功データを5分区切りで最大64件キャッシュ。clear_cache() で解除できる。時刻判定は取得時点で行い、保存済みの場中データを終値へ繰り上げない。

## JSON schema_version 1.0.0

snapshot とCLIは同じ形式。以下の金額と日付は架空の例。

```json
{
  "schema_version": "1.0.0",
  "generated_at": "2026-06-03T00:01:00+00:00",
  "quotes": {
    "SPY": {
      "symbol": "SPY",
      "market": "XNYS",
      "currency": "USD",
      "price": 101.5,
      "date": "2026-06-02",
      "previous_close": 100.0,
      "previous_date": "2026-06-01",
      "expected_date": "2026-06-02",
      "stale": false,
      "fetched_at": "2026-06-03T00:00:58+00:00",
      "source": "yfinance",
      "source_interval": "1d"
    }
  },
  "errors": {}
}
```

取得時刻と生成時刻はUTC。price の基準日は date。market は XTKS、XNYS、crypto、fx のいずれか。source_interval は 1d または 1h。previous_close と previous_date は未取得なら null。stale は価格の基準日が期待日より古い場合に true。価格の正確性を保証するフラグではない。

個別取得の失敗は MarketDataError、対象外の入力は ValueError。複数取得時は成功分を残してエラーを銘柄別に分ける。CLI は errors が空なら終了コード0、部分失敗を含む取得失敗は1。標準出力にはJSONを出す。古い値も返すため受け取り側で必ず stale を確認する。

## 受け入れ条件

同じ銘柄の別表記は1回にまとめる。無効な価格をゼロで補わない。終了前の日足は使わない。取得エラーを他銘柄から分離し、口座情報を含めずに結果を取り出せる。
