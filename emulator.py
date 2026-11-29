"""Эмулятор одного ТПА в консоли: проигрывает смену в ускоренном времени и печатает события
в порядке их возникновения вместе с тревогами OEE-системы.

    python emulator.py                         # S01 со скоростью ×600 (смена за ~48 с)
    python emulator.py --speed 120 --shift S01 --data data/basic
    python emulator.py --data data/unseen --machine TPA-02 --shift S12
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from config import DATA_DIR
from data_loader import DataLoadError, load_data
from live import Replay


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Эмулятор ТПА: поток событий смены в ускоренном времени")
    ap.add_argument("--data", default=str(DATA_DIR / "basic"), help="папка с CSV смены")
    ap.add_argument("--machine", default="TPA-01")
    ap.add_argument("--shift", default="S01")
    ap.add_argument("--speed", type=float, default=600.0, help="во сколько раз быстрее реального времени")
    ap.add_argument("--cycles", action="store_true", help="печатать и каждый цикл")
    args = ap.parse_args(argv)

    try:
        data = load_data(Path(args.data))
        rp = Replay(data, args.machine, args.shift, speed=args.speed, mode="mock")
    except DataLoadError as exc:
        print(f"[ОШИБКА] {exc}")
        return 1

    print(f"Смена {args.shift} · {args.machine} · скорость ×{args.speed:g} "
          f"(смена за {rp.total_s / args.speed:.0f} с). Ctrl+C — остановить.")
    log_i = alert_i = cyc_i = 0
    rp.start()
    try:
        while not rp.done:
            rp.tick()
            st = rp.state
            for ts, _, text in st.log[log_i:]:
                print(f"{ts:%H:%M:%S}  {text}")
            log_i = len(st.log)
            if args.cycles:
                for no, ts, dur, pcs in st.cycles[cyc_i:]:
                    print(f"{ts:%H:%M:%S}    цикл № {no}: {dur:.0f} с, +{pcs:.0f} шт")
                cyc_i = len(st.cycles)
            for a in st.alerts[alert_i:]:
                print(f"{a.ts:%H:%M:%S}  >> [{a.level.upper()}] {a.text}")
            alert_i = len(st.alerts)
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\nОстановлено.")
        return 130
    s = rp.state.snapshot(rp.sim_ts)
    print(f"\nИтог: выпущено {s.produced:.0f} шт; доступность {s.availability * 100:.2f} %, "
          f"производительность {s.performance * 100:.2f} %, качество {s.quality * 100:.2f} %, "
          f"OEE {s.oee * 100:.2f} %." if s.oee is not None else "\nИтог: данные неполные, OEE не рассчитан.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
