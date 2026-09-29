import sheets

def run():
    try:
        ws = sheets.get_market_sheet()
        rows = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
        print(f"[MarketDiag] ACCESS OK rows={len(rows)} cols={max((len(r) for r in rows), default=0)} title={ws.title!r}", flush=True)
        if rows:
            print(f"[MarketDiag] HEADER {rows[0][:12]!r}", flush=True)
    except Exception as exc:
        print(f"[MarketDiag] ACCESS FAIL {type(exc).__name__}: {exc!r}", flush=True)
