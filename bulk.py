#!/usr/bin/env python3
"""
Bulk Trade Volume Bot
─────────────────────
단일 지갑으로 전 심볼 순환 공격적 트레이딩.
마켓 진입 → TP/SL/타임아웃 청산 → 다음 심볼.

환경변수:
  BULK_SECRET_KEY  Solana 지갑 secret key (base58)

사용법:
  python bulk.py setup    레버리지 설정
  python bulk.py faucet   테스트넷 토큰 요청
  python bulk.py balance  잔고 확인
  python bulk.py run      볼륨봇 시작
"""

import os
import sys
import json
import time
import random
import logging
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

log = logging.getLogger("bulkbot")
ROOT = Path(__file__).parent
CFG_PATH = ROOT / "config.json"


def load_cfg() -> dict:
    with open(CFG_PATH) as f:
        return json.load(f)


def get_secret() -> str:
    key = os.environ.get("BULK_SECRET_KEY", "")
    if not key:
        log.error("BULK_SECRET_KEY 환경변수를 설정하시오.")
        log.error("  export BULK_SECRET_KEY='your_base58_secret_key'")
        sys.exit(1)
    return key


def make_client():
    from client import BulkClient
    cfg = load_cfg()
    return BulkClient(get_secret(), cfg["api_url"])


# ─── Commands ─────────────────────────────────────────────


def cmd_faucet():
    c = make_client()
    log.info(f"[{c.pubkey[:16]}...] faucet 요청")
    try:
        res = c.faucet()
        log.info(f"  결과: {json.dumps(res, default=str)[:400]}")
    except Exception as e:
        log.error(f"  실패: {e}")
        log.info("  → early.bulk.trade 웹에서 수동 faucet 수령")


def cmd_setup():
    cfg = load_cfg()
    lev_max = cfg.get("leverage_max", 40)
    c = make_client()
    info = c.exchange_info()
    log.info(f"[{c.pubkey[:16]}...] 레버리지 설정 (max {lev_max}x)")
    for m in info:
        sym = m["symbol"]
        lev = min(lev_max, m.get("maxLeverage", 20))
        try:
            c.set_leverage(sym, lev)
            log.info(f"  {sym}: {lev}x")
        except Exception as e:
            log.warning(f"  {sym}: {e}")
        time.sleep(0.2)
    log.info("setup 완료")


def cmd_balance():
    c = make_client()
    log.info(f"[{c.pubkey[:16]}...]")
    try:
        info = c.account_info()
        log.info(json.dumps(info, indent=2, default=str)[:3000])
    except Exception as e:
        log.error(f"조회 실패: {e}")


def _get_balance(c) -> float:
    """계좌 available balance(USD) 조회."""
    try:
        info = c.account_info()
        # 응답: [{"fullAccount": {"margin": {"availableBalance": 1000.0, ...}}}]
        if isinstance(info, list) and info:
            acct = info[0].get("fullAccount", {})
        elif isinstance(info, dict):
            acct = info.get("fullAccount", info)
        else:
            return 0.0
        margin = acct.get("margin", {})
        return float(margin.get("availableBalance", 0))
    except Exception:
        return 0.0


def cmd_run():
    from client import round_down

    cfg = load_cfg()
    tp_pct = cfg.get("tp_pct", 0.5) / 100
    sl_pct = cfg.get("sl_pct", 2.0) / 100
    max_hold = cfg.get("max_hold_sec", 300)
    interval = cfg.get("interval", 60.0)
    max_cycles = cfg.get("max_cycles", 0)
    lev_min = cfg.get("leverage_min", 20)
    lev_max = cfg.get("leverage_max", 40)

    c = make_client()

    # 시작 시 faucet 자동 claim
    _try_faucet(c)
    last_faucet = time.time()

    info = c.exchange_info()
    specs = {}
    for m in info:
        specs[m["symbol"]] = {
            "min_notional": m.get("minNotional", 1.0),
            "lot_size": m.get("lotSize", 1e-6),
            "tick_size": m.get("tickSize", 0.001),
            "max_leverage": m.get("maxLeverage", 20),
        }
    symbols = list(specs.keys())

    balance = _get_balance(c)
    log.info("=" * 60)
    log.info("  Bulk Volume Bot (ALL-IN)")
    log.info(f"  wallet  : {c.pubkey[:20]}...")
    log.info(f"  balance : ${balance:,.2f}")
    log.info(f"  leverage: {lev_min}~{lev_max}x random")
    log.info(f"  TP: {tp_pct*100:.1f}% | SL: {sl_pct*100:.1f}% | hold: {max_hold}s")
    log.info(f"  interval: {interval}s | symbols: {len(symbols)}")
    log.info(f"  {', '.join(symbols)}")
    log.info("=" * 60)

    cycle = 0
    total_vol = 0.0
    wins = 0
    losses = 0
    sym_idx = 0

    try:
        while True:
            cycle += 1
            if 0 < max_cycles < cycle:
                log.info(f"max_cycles={max_cycles} 도달")
                break

            # 24시간마다 faucet 자동 claim
            if time.time() - last_faucet >= 86400:
                _try_faucet(c)
                last_faucet = time.time()

            symbol = symbols[sym_idx % len(symbols)]
            sym_idx += 1
            sp = specs[symbol]

            try:
                # 1) 잔액 + 현재가 조회
                balance = _get_balance(c)
                if balance <= 0:
                    log.warning(f"[#{cycle}] 잔액 ${balance:.2f} — 조회 재시도")
                    time.sleep(5)
                    balance = _get_balance(c)
                    if balance <= 0:
                        log.error("잔액 0. 종료.")
                        break

                stats = c.stats()
                markets = {m["symbol"]: m for m in stats.get("markets", [])}
                mkt = markets.get(symbol)
                if not mkt:
                    time.sleep(0.5)
                    continue

                entry_price = float(mkt.get("markPrice") or mkt.get("lastPrice", 0))
                if entry_price <= 0:
                    time.sleep(0.5)
                    continue

                # 2) 레버리지 랜덤 선택 + 설정
                sym_max_lev = sp["max_leverage"]
                effective_max = min(lev_max, sym_max_lev)
                effective_min = min(lev_min, effective_max)
                lev = random.randint(effective_min, effective_max)
                try:
                    c.set_leverage(symbol, lev)
                except Exception:
                    pass

                # 3) 수량 = 잔액 전부 * 레버리지 / 가격
                lot = sp["lot_size"]
                raw_size = (balance * lev) / entry_price
                size = round_down(raw_size, lot)
                if size * entry_price < sp["min_notional"] and lot > 0:
                    size += lot
                if size <= 0 or size * entry_price < sp["min_notional"]:
                    log.debug(f"[#{cycle}] {symbol} 사이즈 부족, 건너뜀")
                    continue

                notional = size * entry_price

                # 4) 방향 랜덤
                is_buy = random.choice([True, False])

                # 5) 진입
                res_open = c.market(symbol, is_buy, size)
                open_ok = _is_fill(res_open)
                if not open_ok:
                    log.warning(f"[#{cycle}] {symbol} 진입 실패: {_status_summary(res_open)}")
                    time.sleep(interval)
                    continue

                log.info(
                    f"[#{cycle}] {symbol:15s} {'LONG' if is_buy else 'SHORT'} "
                    f"{lev}x sz={size:.6f} @{entry_price:.4f} "
                    f"(${notional:,.0f} / bal=${balance:,.0f})"
                )

                # 6) TP/SL 모니터링
                tp = entry_price * (1 + tp_pct) if is_buy else entry_price * (1 - tp_pct)
                sl = entry_price * (1 - sl_pct) if is_buy else entry_price * (1 + sl_pct)
                exit_reason = "TIMEOUT"
                exit_price = entry_price

                start = time.time()
                while time.time() - start < max_hold:
                    time.sleep(2)
                    try:
                        st = c.stats()
                        mk = {m["symbol"]: m for m in st.get("markets", [])}
                        cur = float(mk.get(symbol, {}).get("markPrice", 0))
                        if cur <= 0:
                            continue
                        exit_price = cur

                        if is_buy:
                            if cur >= tp:
                                exit_reason = "TP"
                                break
                            if cur <= sl:
                                exit_reason = "SL"
                                break
                        else:
                            if cur <= tp:
                                exit_reason = "TP"
                                break
                            if cur >= sl:
                                exit_reason = "SL"
                                break
                    except Exception:
                        pass

                # 7) 청산
                res_close = c.market(symbol, not is_buy, size)
                close_ok = _is_fill(res_close)

                pnl_pct = ((exit_price - entry_price) / entry_price * 100) if is_buy \
                    else ((entry_price - exit_price) / entry_price * 100)

                if pnl_pct > 0:
                    wins += 1
                else:
                    losses += 1

                vol = 2 * notional
                total_vol += vol
                new_bal = _get_balance(c)

                log.info(
                    f"  → {exit_reason:7s} @{exit_price:.4f} "
                    f"pnl={pnl_pct:+.3f}% {'CLO' if close_ok else 'FAIL'} "
                    f"vol=${vol:,.0f} total=${total_vol:,.0f} "
                    f"bal=${new_bal:,.0f} W/L={wins}/{losses}"
                )

            except Exception as e:
                log.error(f"[#{cycle}] {symbol} 에러: {e}")

            time.sleep(interval)

    except KeyboardInterrupt:
        pass
    finally:
        log.info(f"\n{'=' * 60}")
        log.info(f"  종료: {cycle} 사이클 | vol=${total_vol:,.0f} | W/L={wins}/{losses}")
        log.info(f"{'=' * 60}")
        try:
            c.cancel_all()
        except Exception:
            pass


def _try_faucet(c):
    """Faucet(USDC claim) 시도. 24h 쿨다운이면 무시."""
    try:
        res = c.faucet()
        s = json.dumps(res, default=str)
        if "depositFailed" in s or "24 hours" in s:
            log.debug("Faucet: 24h 쿨다운 중")
        else:
            log.info(f"Faucet claim 성공: {s[:200]}")
    except Exception as e:
        log.debug(f"Faucet 실패: {e}")


def _is_fill(res) -> bool:
    s = json.dumps(res, default=str)
    return "filled" in s or "partiallyFilled" in s


def _status_summary(res) -> str:
    try:
        statuses = (res.get("response", {}).get("data", {}).get("statuses")
                    or res.get("data", {}).get("statuses")
                    or res.get("statuses")
                    or [])
        if statuses:
            return str(statuses[0])[:100]
    except Exception:
        pass
    return str(res)[:100]


# ─── Main ─────────────────────────────────────────────────


def main():
    try:
        cfg = load_cfg()
        level = cfg.get("log_level", "INFO")
    except Exception:
        level = "INFO"

    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    commands = {
        "setup": cmd_setup,
        "faucet": cmd_faucet,
        "balance": cmd_balance,
        "run": cmd_run,
    }

    fn = commands.get(cmd)
    if fn:
        fn()
    else:
        print("Bulk Volume Bot\n")
        print("  python bulk.py setup    레버리지 설정")
        print("  python bulk.py faucet   테스트넷 토큰 요청")
        print("  python bulk.py balance  잔고 확인")
        print("  python bulk.py run      볼륨봇 시작")
        print()
        print("환경변수: BULK_SECRET_KEY=<base58 secret key>")


if __name__ == "__main__":
    main()
