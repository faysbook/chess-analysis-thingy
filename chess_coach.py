#!/usr/bin/env python3
"""
Chess Coach - reads a chess board from your screen and rates every move with
Stockfish (Brilliant / Great / Best / Tricky / Excellent / Good / Miss /
Inaccuracy / Mistake / Blunder), like chess.com's game review, but live.

SETUP
  1. Install Stockfish (https://stockfishchess.org/download/) and make sure
     `stockfish` is on your PATH, or pass --stockfish /path/to/stockfish
  2. pip install python-chess mss numpy pillow
  3. python chess_coach.py

USE
  - Open chess.com (or lichess) with the DEFAULT piece set and a flat board theme.
  - Run the app and drag a box over the board (just the 8x8 squares).
  - Start / show a game at the STARTING position. The app learns the pieces from
    it and then follows the game, rating both sides' moves as they happen.
  - New game (starting position shown again) resets automatically.
"""
import argparse, math, queue, shutil, subprocess, sys, threading, time
import tkinter as tk

import chess, chess.engine
import mss
import numpy as np
from PIL import Image

N = 32            # squares are normalised to N x N pixels
MIN_PIXELS = 40   # min "piece pixels" for a square to count as occupied
WHITE_BRIGHT = 135
VAL = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 99}

COLORS = {"Brilliant": "#1baca6", "Great": "#5c8bb0", "Best": "#96bc4b", "Tricky": "#b07cd8",
          "Excellent": "#7fb069", "Good": "#a3a98a", "Miss": "#e8873a", "Inaccuracy": "#f2c744",
          "Mistake": "#e58f2a", "Blunder": "#ca3431"}


# ----------------------------------------------------------------- screen reading
def select_region():
    root = tk.Tk()
    root.attributes("-fullscreen", True, "-alpha", 0.3, "-topmost", True)
    root.configure(bg="black")
    c = tk.Canvas(root, bg="black", highlightthickness=0, cursor="crosshair")
    c.pack(fill="both", expand=True)
    c.create_text(root.winfo_screenwidth() // 2, 60, fill="white", font=("Helvetica", 22),
                  text="Drag a box over the chess board (squares only)")
    st = {}

    def down(e):
        st["x0"], st["y0"] = e.x, e.y
        st["r"] = c.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=3)

    def move(e): c.coords(st["r"], st["x0"], st["y0"], e.x, e.y)

    def up(e):
        st["x1"], st["y1"] = e.x, e.y
        st["sw"] = root.winfo_screenwidth()
        root.destroy()

    c.bind("<ButtonPress-1>", down); c.bind("<B1-Motion>", move); c.bind("<ButtonRelease-1>", up)
    root.bind("<Escape>", lambda e: sys.exit(0))
    root.mainloop()
    if "x1" not in st:
        sys.exit(0)
    mon = mss.mss().monitors[1]
    k = mon["width"] / st["sw"]  # handles HiDPI scaling
    x0, x1 = sorted((st["x0"], st["x1"])); y0, y1 = sorted((st["y0"], st["y1"]))
    side = int(min(x1 - x0, y1 - y0) * k)
    return {"left": mon["left"] + int(x0 * k), "top": mon["top"] + int(y0 * k), "width": side, "height": side}


def read_cells(sct, reg):
    """-> 64 (mask, brightness|None) in view order (row 0 = top of screen)."""
    shot = np.array(sct.grab(reg))[:, :, 2::-1]  # BGRA -> RGB
    h, w = shot.shape[:2]
    cells = []
    for r in range(8):
        for c in range(8):
            sq = np.ascontiguousarray(shot[round(r * h / 8):round((r + 1) * h / 8),
                                           round(c * w / 8):round((c + 1) * w / 8)])
            a = np.asarray(Image.fromarray(sq).resize((N, N), Image.BILINEAR)).astype(int)
            edge = np.concatenate([a[N // 2 - 2:N // 2 + 3, 1:3].reshape(-1, 3),
                                   a[N // 2 - 2:N // 2 + 3, N - 3:N - 1].reshape(-1, 3)])
            bg = np.median(edge, axis=0)                      # square colour (incl. highlights)
            mask = np.abs(a - bg).max(axis=2) > 14           # pixels that are "piece"
            mask[:4] = mask[-4:] = False; mask[:, :4] = mask[:, -4:] = False  # drop coordinate labels
            br = a.mean(axis=2)[mask].mean() if mask.sum() >= MIN_PIXELS else None
            cells.append((mask, br))
    return cells


def view_to_square(i, white_bottom):
    r, c = divmod(i, 8)
    return chess.square(c, 7 - r) if white_bottom else chess.square(7 - c, r)


def is_start(cells):
    occ = [b is not None for _, b in cells]
    return all(occ[:16]) and all(occ[48:]) and not any(occ[16:48])


def learn(cells):
    white_bottom = np.mean([b for _, b in cells[56:]]) > WHITE_BRIGHT
    acc = {}
    start = chess.Board()
    for i, (m, _) in enumerate(cells):
        p = start.piece_at(view_to_square(i, white_bottom))
        if p:
            acc.setdefault((p.color, p.piece_type), []).append(m.astype(float))
    tmpl = {True: {}, False: {}}
    for (col, pt), ms in acc.items():
        tmpl[col][pt] = np.mean(ms, axis=0)
    return white_bottom, tmpl


def iou(m, t):
    return np.minimum(m, t).sum() / max(np.maximum(m, t).sum(), 1)


def observe(cells, tmpl, white_bottom):
    obs = {}
    for i, (m, br) in enumerate(cells):
        if br is None:
            continue
        col = br > WHITE_BRIGHT
        pt = max(tmpl[col], key=lambda t: iou(m, tmpl[col][t]))
        obs[view_to_square(i, white_bottom)] = (pt, col)
    return obs


def placement(board):
    return {s: (p.piece_type, p.color) for s, p in board.piece_map().items()}


def find_moves(board, obs):
    for m in board.legal_moves:
        b = board.copy(); b.push(m)
        if placement(b) == obs:
            return [m]
    for m in board.legal_moves:          # opponent replied before we looked
        b = board.copy(); b.push(m)
        for m2 in b.legal_moves:
            b2 = b.copy(); b2.push(m2)
            if placement(b2) == obs:
                return [m, m2]
    return None


# ----------------------------------------------------------------- analysis
def open_engine(path):
    """Start Stockfish without popping up a console window (needed for windowed Windows apps)."""
    kw = {"stderr": subprocess.DEVNULL}
    if sys.platform.startswith("win"):
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    eng = chess.engine.SimpleEngine.popen_uci(path, **kw)
    try: eng.configure({"Threads": 2})
    except Exception: pass
    return eng


def wp(cp):  # win probability (%) from centipawns, chess.com-style curve
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def analyse(engine, board, t):
    if board.is_game_over():
        return []
    infos = engine.analyse(board, chess.engine.Limit(time=t), multipv=3)
    return [(i["pv"][0], i["score"].pov(board.turn).score(mate_score=10000)) for i in infos]


def is_sacrifice(before, move):
    p = before.piece_at(move.from_square)
    if not p or p.piece_type in (chess.PAWN, chess.KING):
        return False
    cap = before.piece_at(move.to_square)
    gained = VAL[cap.piece_type] if cap else 0
    after = before.copy(); after.push(move)
    opp = after.turn
    attackers = after.attackers(opp, move.to_square)
    if not attackers:
        return False
    cheapest = min(VAL[after.piece_type_at(s)] for s in attackers)
    defended = bool(after.attackers(not opp, move.to_square))
    return VAL[p.piece_type] - gained >= 2 and (cheapest < VAL[p.piece_type] or not defended)


def classify(before, move, before_lines, after, after_lines, opp_erred):
    mover = before.turn
    best_move, best_cp = before_lines[0]
    wp_best = wp(best_cp)
    if after.is_checkmate():
        wp_played = 100
    elif not after_lines:
        wp_played = 50
    else:
        wp_played = wp(-after_lines[0][1])
    is_best = move == best_move
    loss = 0 if is_best else max(0, wp_best - wp_played)

    if loss >= 20: return "Blunder", loss
    if loss >= 5:
        if opp_erred and wp_best >= 70: return "Miss", loss
        return ("Mistake" if loss >= 10 else "Inaccuracy"), loss
    if loss <= 2 and wp_best < 92 and wp_played > 45 and is_sacrifice(before, move):
        return "Brilliant", loss
    only_move = len(before_lines) > 1 and wp_best - wp(before_lines[1][1]) >= 15
    if is_best and only_move and 35 <= wp_best < 96:
        return "Great", loss
    if is_best: return "Best", loss
    if len(after_lines) > 1 and wp(after_lines[0][1]) - wp(after_lines[1][1]) >= 20:
        return "Tricky", loss            # opponent now has only one good reply
    return ("Excellent" if loss < 2 else "Good"), loss


def fmt_eval(cp_white):
    if abs(cp_white) >= 9000:
        return "mate"
    return f"{cp_white / 100:+.2f}"


# ----------------------------------------------------------------- worker thread
def worker(args, q, region, stop):
    try:
        engine = open_engine(args.stockfish)
        last_n = -1
        board, lines, tmpl, white_bottom = chess.Board(), [], None, True
        last_obs, stable, opp_erred = None, 0, False
        q.put(("status", "Waiting for the starting position on screen..."))
        with mss.mss() as sct:
            while not stop.is_set():
                time.sleep(0.25)
                cells = read_cells(sct, region)
                if is_start(cells):
                    if tmpl is None or board.move_stack:
                        white_bottom, tmpl = learn(cells)
                        board = chess.Board(); lines = analyse(engine, board, args.time)
                        opp_erred = False; last_obs = None
                        q.put(("reset", "You are " + ("White" if white_bottom else "Black") + ". Make a move!"))
                    continue
                if tmpl is None:
                    n = sum(b is not None for _, b in cells)
                    if n != last_n:
                        last_n = n
                        q.put(("status", f"Waiting for the starting position... I can see {n} pieces (a new game "
                                         "has 32 in the starting layout). Make sure the box covers only the 8x8 board."))
                    continue
                obs = observe(cells, tmpl, white_bottom)
                if obs == placement(board):
                    last_obs, stable = None, 0
                    continue
                stable = stable + 1 if obs == last_obs else 1
                last_obs = obs
                if stable != 2:           # wait for animations to settle, try once per change
                    continue
                seq = find_moves(board, obs)
                if not seq:
                    continue
                for mv in seq:
                    before, before_lines = board.copy(), lines
                    san, num = before.san(mv), before.fullmove_number
                    side = "White" if before.turn else "Black"
                    board.push(mv)
                    lines = analyse(engine, board, args.time)
                    label, loss = classify(before, mv, before_lines, board, lines, opp_erred)
                    opp_erred = label in ("Mistake", "Blunder")
                    cp_w = (-lines[0][1] if lines else 0) * (1 if before.turn else -1)
                    q.put(("move", dict(label=label, side=side, san=san, num=num, loss=loss,
                                        best=before.san(before_lines[0][0]), eval=fmt_eval(cp_w))))
        engine.quit()
    except Exception as e:
        q.put(("status", f"Error: {type(e).__name__}: {e}"))


# ----------------------------------------------------------------- UI
def run_ui(q, stop):
    root = tk.Tk()
    root.title("Chess Coach"); root.geometry("340x440+20+20"); root.configure(bg="#262421")
    root.attributes("-topmost", True)
    big = tk.Label(root, text="Chess Coach", font=("Helvetica", 30, "bold"), bg="#262421", fg="white")
    big.pack(pady=(16, 2))
    sub = tk.Label(root, text="Starting...", font=("Helvetica", 12), bg="#262421", fg="#bbb",
                   wraplength=310, justify="center")
    sub.pack(pady=(0, 8))
    log = tk.Text(root, bg="#1e1c1a", fg="#ddd", font=("Courier", 11), state="disabled", bd=0)
    log.pack(fill="both", expand=True, padx=10, pady=(0, 10))
    for k, v in COLORS.items():
        log.tag_configure(k, foreground=v)

    def poll():
        try:
            while True:
                kind, d = q.get_nowait()
                if kind == "status":
                    sub.config(text=d)
                elif kind == "reset":
                    big.config(text="New game", fg="white"); sub.config(text=d)
                    log.config(state="normal"); log.delete("1.0", "end"); log.config(state="disabled")
                else:
                    big.config(text=d["label"], fg=COLORS[d["label"]])
                    sub.config(text=f"{d['side']} played {d['san']}\nEval {d['eval']}  |  "
                                    f"engine best: {d['best']}  |  win% lost: {d['loss']:.1f}")
                    dots = "" if d["side"] == "White" else "..."
                    log.config(state="normal")
                    log.insert("end", f"{d['num']}.{dots}{d['san']:<8} {d['label']}\n", d["label"])
                    log.see("end"); log.config(state="disabled")
        except queue.Empty:
            pass
        root.after(150, poll)

    def close():
        stop.set(); root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    poll(); root.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stockfish", default=shutil.which("stockfish"), help="path to Stockfish binary")
    ap.add_argument("--time", type=float, default=0.5, help="seconds of analysis per position")
    args = ap.parse_args()
    if not args.stockfish:
        sys.exit("Stockfish not found. Install it and/or pass --stockfish /path/to/stockfish")
    region = select_region()
    q, stop = queue.Queue(), threading.Event()
    threading.Thread(target=worker, args=(args, q, region, stop), daemon=True).start()
    run_ui(q, stop)


if __name__ == "__main__":
    main()
