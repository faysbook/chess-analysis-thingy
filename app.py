#!/usr/bin/env python3
"""
Chess Coach - desktop app.   Run:  python app.py      (keep chess_coach.py next to it)
Tabs: Games (chess.com sync) | Review (board, eval graph, move ratings) | Live Coach | Settings
Build a double-click app:  pip install pyinstaller && pyinstaller --noconsole --onefile --name ChessCoach app.py
"""
import io, json, math, os, queue, shutil, stat, sys, threading, webbrowser
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import datetime
from types import SimpleNamespace
from urllib.request import Request, urlopen

import chess, chess.engine, chess.pgn, mss
import chess_coach as cc

HOME = os.path.join(os.path.expanduser("~"), ".chess_coach")
os.makedirs(os.path.join(HOME, "analysis"), exist_ok=True)
CFG_PATH = os.path.join(HOME, "config.json")
UA = {"User-Agent": "ChessCoach/1.0 (personal game analysis)"}
BG, FG, PANEL = "#262421", "#e8e6e3", "#1e1c1a"
COLORS = cc.COLORS
SYM = {"Brilliant": "!!", "Great": "!", "Best": "*", "Tricky": "?!", "Excellent": "+", "Good": "",
       "Miss": "x", "Inaccuracy": "?!", "Mistake": "?", "Blunder": "??"}
GLYPH = {"p": "♟", "n": "♞", "b": "♝", "r": "♜", "q": "♛", "k": "♚"}
DRAWS = {"agreed", "repetition", "stalemate", "insufficient", "50move", "timevsinsufficient"}


def api(url):
    with urlopen(Request(url, headers=UA), timeout=20) as r:
        return json.load(r)


def bundled_sf():
    """Stockfish packed inside the app (or sitting next to app.py)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, "stockfish.exe" if sys.platform.startswith("win") else "stockfish")
    if os.path.isfile(p):
        try: os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        except OSError: pass
        return p
    return ""


def gkey(g): return g["url"].rstrip("/").split("/")[-1]
def apath(g): return os.path.join(HOME, "analysis", gkey(g) + ".json")


def parse_game(g, user):
    w, b = g["white"], g["black"]
    white = w["username"].lower() == user.lower()
    me, opp = (w, b) if white else (b, w)
    r = me["result"]
    return dict(url=g["url"], pgn=g["pgn"], date=g.get("end_time", 0), white=white, opp=opp["username"],
                rating=me.get("rating"), result="Win" if r == "win" else "Draw" if r in DRAWS else "Loss",
                cls=g.get("time_class", ""))


def accuracy(losses):
    if not losses: return 0
    return sum(max(0, min(100, 103.1668 * math.exp(-0.04354 * l) - 3.1669)) for l in losses) / len(losses)


def review_game(engine, pgn, t, progress):
    game = chess.pgn.read_game(io.StringIO(pgn))
    board, moves = game.board(), list(game.mainline_moves())
    lines, out, erred = cc.analyse(engine, board, t), [], False
    for i, mv in enumerate(moves):
        before, san, white = board.copy(), board.san(mv), board.turn
        board.push(mv)
        lines2 = cc.analyse(engine, board, t)
        label, loss = cc.classify(before, mv, lines, board, lines2, erred)
        erred = label in ("Mistake", "Blunder")
        if board.is_checkmate(): cp = 10000 if white else -10000
        elif lines2: cp = lines2[0][1] if board.turn else -lines2[0][1]
        else: cp = 0
        out.append(dict(san=san, white=white, n=before.fullmove_number, label=label, loss=loss,
                        best=before.san(lines[0][0]) if lines else "", cp=cp, fen=board.fen(), uci=mv.uci()))
        lines = lines2
        progress(i + 1, len(moves))
    ls = lambda w: [m["loss"] for m in out if m["white"] == w]
    return dict(moves=out, acc_w=accuracy(ls(True)), acc_b=accuracy(ls(False)))


class App:
    def __init__(self):
        self.cfg = dict(username="", stockfish=bundled_sf() or shutil.which("stockfish") or "", time=0.3, months=3)
        if os.path.exists(CFG_PATH):
            self.cfg.update(json.load(open(CFG_PATH)))
        if not os.path.exists(self.cfg["stockfish"] or ""):   # bundled path changes on every launch
            self.cfg["stockfish"] = bundled_sf() or shutil.which("stockfish") or ""
        self.q, self.lq = queue.Queue(), queue.Queue()
        self.games, self.rv, self.busy, self.live_stop = [], None, False, None
        r = self.root = tk.Tk()
        r.title("Chess Coach"); r.geometry("980x640"); r.configure(bg=BG)
        st = ttk.Style(); st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL)
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=24)
        st.configure("TNotebook.Tab", padding=(16, 6)); st.map("TNotebook.Tab", background=[("selected", "#3a3733")])
        self.nb = ttk.Notebook(r); self.nb.pack(fill="both", expand=True)
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(r, textvariable=self.status_var, anchor="w", bg=PANEL, fg="#aaa").pack(fill="x")
        self.build_games(); self.build_review(); self.build_live(); self.build_settings()
        r.bind("<Left>", lambda e: self.step(-1)); r.bind("<Right>", lambda e: self.step(1))
        user = self.cfg["username"]
        gp = os.path.join(HOME, f"games_{user}.json")
        if user and os.path.exists(gp):
            self.set_games(json.load(open(gp)))
        if not (user and self.cfg["stockfish"]):
            self.nb.select(self.t_set); self.status("Welcome! Connect chess.com and set the Stockfish path.")
        self.test_engine(quiet=True); self.poll(); r.protocol("WM_DELETE_WINDOW", self.close); r.mainloop()

    # ---------------------------------------------------------------- helpers
    def ui(self, fn): self.q.put(fn)
    def status(self, s): self.status_var.set(s)

    def poll(self):
        try:
            while True: self.q.get_nowait()()
        except queue.Empty: pass
        try:
            while True: self.live_event(*self.lq.get_nowait())
        except queue.Empty: pass
        self.root.after(100, self.poll)

    def close(self):
        if self.live_stop: self.live_stop.set()
        self.root.destroy()

    def fail(self, title, e):
        import traceback
        log = os.path.join(HOME, "log.txt")
        try: open(log, "a").write("".join(traceback.format_exception(type(e), e, e.__traceback__)) + "\n")
        except OSError: pass
        self.status(f"{title}: {e}")
        messagebox.showerror(title, f"{type(e).__name__}: {e}\n\nDetails saved to {log}")

    def test_engine(self, quiet=False):
        path = self.cfg["stockfish"]
        if not (path and os.path.exists(path)):
            return None if quiet else self.need_engine()

        def job():
            try:
                eng = cc.open_engine(path); name = eng.id.get("name", "Stockfish"); eng.quit()
                self.ui(lambda: (self.status(f"Engine OK: {name}"),
                                 None if quiet else messagebox.showinfo("Engine", f"Engine works: {name}")))
            except Exception as e:
                self.ui(lambda e=e: self.fail("Engine failed to start", e))
        threading.Thread(target=job, daemon=True).start()

    def need_engine(self):
        if not (self.cfg["stockfish"] and os.path.exists(self.cfg["stockfish"])):
            messagebox.showinfo("Stockfish needed", "Set the Stockfish path in Settings first.")
            self.nb.select(self.t_set); return False
        return True

    def tab(self, name):
        f = ttk.Frame(self.nb); self.nb.add(f, text=name); return f

    # ---------------------------------------------------------------- games tab
    def build_games(self):
        f = self.t_games = self.tab("Games")
        top = ttk.Frame(f); top.pack(fill="x", padx=10, pady=8)
        ttk.Button(top, text="Sync from chess.com", command=self.sync).pack(side="left")
        ttk.Button(top, text="Analyze selected", command=self.analyze_selected).pack(side="left", padx=6)
        ttk.Button(top, text="Analyze latest 10", command=self.analyze_latest).pack(side="left")
        self.stats_var = tk.StringVar(value="Connect your account in Settings, then sync.")
        ttk.Label(f, textvariable=self.stats_var, font=("Helvetica", 12, "bold")).pack(anchor="w", padx=12)
        cols = ("date", "color", "opp", "result", "type", "rating", "acc")
        self.gtree = ttk.Treeview(f, columns=cols, show="headings")
        for c, w, t in zip(cols, (100, 70, 200, 80, 90, 80, 100),
                           ("Date", "Color", "Opponent", "Result", "Type", "Rating", "Accuracy")):
            self.gtree.heading(c, text=t); self.gtree.column(c, width=w, anchor="w")
        for tag, col in (("Win", "#96bc4b"), ("Loss", "#ca3431"), ("Draw", "#aaaaaa")):
            self.gtree.tag_configure(tag, foreground=col)
        self.gtree.pack(fill="both", expand=True, padx=10, pady=8)
        self.gtree.bind("<Double-1>", lambda e: self.analyze_selected())

    def load_analysis(self, g):
        p = apath(g)
        return json.load(open(p)) if os.path.exists(p) else None

    def set_games(self, games):
        self.games = games
        self.gtree.delete(*self.gtree.get_children())
        w = d = l = 0; accs = []
        for g in games:
            a = self.load_analysis(g)
            acc = (a["acc_w"] if g["white"] else a["acc_b"]) if a else None
            if acc is not None: accs.append(acc)
            w += g["result"] == "Win"; d += g["result"] == "Draw"; l += g["result"] == "Loss"
            self.gtree.insert("", "end", iid=gkey(g), tags=(g["result"],), values=(
                datetime.fromtimestamp(g["date"]).strftime("%Y-%m-%d"), "White" if g["white"] else "Black",
                g["opp"], g["result"], g["cls"], g["rating"], f"{acc:.1f}%" if acc is not None else "-"))
        n = len(games)
        self.stats_var.set(f"{n} games  |  W {w}  D {d}  L {l}  ({100 * w // max(n, 1)}% wins)" +
                           (f"  |  avg accuracy {sum(accs) / len(accs):.1f}% ({len(accs)} analyzed)" if accs else ""))

    def sync(self):
        user = self.cfg["username"]
        if not user: self.nb.select(self.t_set); return self.status("Connect your chess.com username first.")
        self.status("Syncing games...")

        def job():
            try:
                arch = api(f"https://api.chess.com/pub/player/{user}/games/archives")["archives"][-int(self.cfg["months"]):]
                games = [parse_game(g, user) for u in reversed(arch) for g in reversed(api(u)["games"])
                         if g.get("rules") == "chess" and g.get("pgn")]
                json.dump(games, open(os.path.join(HOME, f"games_{user}.json"), "w"))
                self.ui(lambda: (self.set_games(games), self.status(f"Synced {len(games)} games.")))
            except Exception as e:
                msg = str(e); self.ui(lambda: self.status(f"Sync failed: {msg}"))
        threading.Thread(target=job, daemon=True).start()

    def selected_game(self):
        s = self.gtree.selection()
        return next((g for g in self.games if gkey(g) == s[0]), None) if s else None

    def analyze_selected(self):
        g = self.selected_game()
        if not g: return self.status("Select a game first.")
        if os.path.exists(apath(g)): return self.open_review(g)
        self.analyze([g])

    def analyze_latest(self):
        todo = [g for g in self.games if not os.path.exists(apath(g))][:10]
        if todo: self.analyze(todo)
        else: self.status("Latest games are already analyzed.")

    def analyze(self, games):
        if not self.need_engine(): return
        if self.busy: return self.status("Already analyzing, please wait...")
        self.busy = True

        def job():
            try:
                eng = cc.open_engine(self.cfg["stockfish"])
                for gi, g in enumerate(games):
                    cb = lambda i, n, gi=gi: self.ui(lambda: self.status(
                        f"Analyzing game {gi + 1}/{len(games)} - move {i}/{n}"))
                    json.dump(review_game(eng, g["pgn"], float(self.cfg["time"]), cb), open(apath(g), "w"))
                eng.quit()
                self.ui(lambda: self.done(games))
            except Exception as e:
                self.ui(lambda e=e: self.fail("Analysis failed", e))
            finally:
                self.busy = False
        threading.Thread(target=job, daemon=True).start()

    def done(self, games):
        self.set_games(self.games); self.status("Analysis complete.")
        if len(games) == 1: self.open_review(games[0])

    # ---------------------------------------------------------------- review tab
    def build_review(self):
        f = self.t_rev = self.tab("Review")
        left = ttk.Frame(f); left.pack(side="left", padx=10, pady=10)
        self.cv = tk.Canvas(left, width=400, height=400, bg=BG, highlightthickness=0); self.cv.pack()
        nav = ttk.Frame(left); nav.pack(pady=4)
        for t, d in (("|<", -999), ("<", -1), (">", 1), (">|", 999)):
            ttk.Button(nav, text=t, width=4, command=lambda d=d: self.step(d)).pack(side="left", padx=2)
        self.graph = tk.Canvas(left, width=400, height=90, bg="#333", highlightthickness=0); self.graph.pack()
        self.graph.bind("<Button-1>", lambda e: self.rv and self.set_idx(int(e.x / 400 * len(self.rv["a"]["moves"]))))
        self.info = ttk.Label(left, text="Open a game from the Games tab.", wraplength=400, font=("Helvetica", 12))
        self.info.pack(pady=6)
        right = ttk.Frame(f); right.pack(side="left", fill="both", expand=True, padx=10, pady=10)
        self.summary = ttk.Label(right, text="", wraplength=450, font=("Helvetica", 12, "bold"))
        self.summary.pack(anchor="w")
        self.mtree = ttk.Treeview(right, columns=("n", "san", "label", "loss"), show="headings")
        for c, w, t in (("n", 50, "#"), ("san", 90, "Move"), ("label", 110, "Rating"), ("loss", 70, "Win% lost")):
            self.mtree.heading(c, text=t); self.mtree.column(c, width=w)
        for k, v in COLORS.items(): self.mtree.tag_configure(k, foreground=v)
        self.mtree.pack(fill="both", expand=True, pady=6)
        self.mtree.bind("<<TreeviewSelect>>", self.on_msel)

    def open_review(self, g):
        a = self.load_analysis(g)
        self.rv = dict(g=g, a=a, idx=-1)
        self.mtree.delete(*self.mtree.get_children())
        for i, m in enumerate(a["moves"]):
            self.mtree.insert("", "end", iid=str(i), tags=(m["label"],), values=(
                f"{m['n']}." if m["white"] else f"{m['n']}...", m["san"], m["label"], f"{m['loss']:.0f}"))
        mine = [m["label"] for m in a["moves"] if m["white"] == g["white"]]
        counts = "  ".join(f"{k} {mine.count(k)}" for k in COLORS if mine.count(k))
        me, op = (a["acc_w"], a["acc_b"]) if g["white"] else (a["acc_b"], a["acc_w"])
        self.summary.config(text=f"vs {g['opp']} ({g['result']})   You {me:.1f}%  |  Opp {op:.1f}%\n{counts}")
        self.nb.select(self.t_rev); self.set_idx(-1, force=True)

    def step(self, d):
        if self.rv and self.nb.select() == str(self.t_rev):
            self.set_idx(-1 if d == -999 else 10 ** 6 if d == 999 else self.rv["idx"] + d)

    def on_msel(self, _):
        s = self.mtree.selection()
        if s and self.rv: self.set_idx(int(s[0]), from_tree=True)

    def set_idx(self, i, force=False, from_tree=False):
        ms = self.rv["a"]["moves"]
        i = max(-1, min(len(ms) - 1, i))
        if i == self.rv["idx"] and not force: return
        self.rv["idx"] = i
        if not from_tree:
            if i >= 0: self.mtree.selection_set(str(i)); self.mtree.see(str(i))
            else: self.mtree.selection_remove(*self.mtree.selection())
        self.draw_board(); self.draw_graph()
        if i < 0: self.info.config(text="Start position")
        else:
            m = ms[i]
            self.info.config(text=f"{m['san']}: {m['label']}   (eval {cc.fmt_eval(m['cp'])})" +
                             ("" if m["label"] in ("Best", "Great", "Brilliant") else f"\nEngine preferred {m['best']}"))

    def draw_board(self):
        c, S, ms, i = self.cv, 50, self.rv["a"]["moves"], self.rv["idx"]
        flip = not self.rv["g"]["white"]
        board = chess.Board(ms[i]["fen"] if i >= 0 else chess.STARTING_FEN)
        last = chess.Move.from_uci(ms[i]["uci"]) if i >= 0 else None
        c.delete("all")
        for sq in chess.SQUARES:
            f, r = chess.square_file(sq), chess.square_rank(sq)
            x, y = (7 - f if flip else f) * S, (r if flip else 7 - r) * S
            light = (f + r) % 2 == 1
            col = "#eeeed2" if light else "#769656"
            if last and sq in (last.from_square, last.to_square): col = "#f6f669" if light else "#bbcb2b"
            c.create_rectangle(x, y, x + S, y + S, fill=col, width=0)
            p = board.piece_at(sq)
            if p:
                g = GLYPH[p.symbol().lower()]
                if p.color: c.create_text(x + S / 2 + 1, y + S / 2 + 1, text=g, font=("Arial", 32), fill="black")
                c.create_text(x + S / 2, y + S / 2, text=g, font=("Arial", 32), fill="white" if p.color else "black")
            if last and sq == last.to_square:
                lab = ms[i]["label"]
                c.create_oval(x + S - 20, y + 1, x + S - 1, y + 20, fill=COLORS[lab], outline="white")
                c.create_text(x + S - 10, y + 10, text=SYM[lab] or "o", fill="white", font=("Arial", 8, "bold"))

    def draw_graph(self):
        g, ms, W, H = self.graph, self.rv["a"]["moves"], 400, 90
        g.delete("all")
        if not ms: return
        pts = [(W * (k + 1) / len(ms), H * (1 - cc.wp(m["cp"]) / 100)) for k, m in enumerate(ms)]
        g.create_polygon([(0, H), (0, H / 2)] + pts + [(W, H)], fill="#e8e6e3", outline="")
        g.create_line(0, H / 2, W, H / 2, fill="#777")
        i = self.rv["idx"]
        if i >= 0: g.create_line(pts[i][0], 0, pts[i][0], H, fill="#ca3431", width=2)

    # ---------------------------------------------------------------- live coach tab
    def build_live(self):
        f = self.tab("Live Coach")
        self.live_btn = ttk.Button(f, text="Start live coach (select board)", command=self.toggle_live)
        self.live_btn.pack(pady=12)
        self.lbig = tk.Label(f, text="Not running", font=("Helvetica", 34, "bold"), bg=BG, fg=FG); self.lbig.pack()
        self.lsub = tk.Label(f, text="Open a NEW game (board at the starting position), click Start, then drag a box over just the 8x8 board.",
                             bg=BG, fg="#bbb", font=("Helvetica", 12), wraplength=600); self.lsub.pack(pady=6)
        self.llog = tk.Text(f, bg=PANEL, fg="#ddd", font=("Courier", 12), state="disabled", bd=0)
        self.llog.pack(fill="both", expand=True, padx=10, pady=10)
        for k, v in COLORS.items(): self.llog.tag_configure(k, foreground=v)

    def toggle_live(self):
        if self.live_stop:
            self.live_stop.set(); self.live_stop = None
            self.live_btn.config(text="Start live coach (select board)"); self.lbig.config(text="Stopped", fg=FG)
            return
        if not self.need_engine(): return
        region = self.pick_region()
        if not region: return
        self.live_stop = threading.Event()
        args = SimpleNamespace(stockfish=self.cfg["stockfish"], time=max(0.3, float(self.cfg["time"])))
        threading.Thread(target=cc.worker, args=(args, self.lq, region, self.live_stop), daemon=True).start()
        self.live_btn.config(text="Stop live coach"); self.lbig.config(text="Watching...", fg=FG)

    def pick_region(self):
        self.root.withdraw()
        top = tk.Toplevel(self.root)
        top.attributes("-fullscreen", True, "-alpha", 0.3, "-topmost", True); top.configure(bg="black")
        c = tk.Canvas(top, bg="black", highlightthickness=0, cursor="crosshair"); c.pack(fill="both", expand=True)
        c.create_text(top.winfo_screenwidth() // 2, 60, fill="white", font=("Helvetica", 22),
                      text="Drag a box over the chess board (squares only). Esc to cancel.")
        st = {}
        def down(e): st.update(x0=e.x, y0=e.y, r=c.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=3))
        def move(e): c.coords(st["r"], st["x0"], st["y0"], e.x, e.y)
        def up(e): st.update(x1=e.x, y1=e.y, sw=top.winfo_screenwidth()); top.destroy()
        c.bind("<ButtonPress-1>", down); c.bind("<B1-Motion>", move); c.bind("<ButtonRelease-1>", up)
        top.bind("<Escape>", lambda e: top.destroy()); top.focus_force()
        self.root.wait_window(top); self.root.deiconify()
        if "x1" not in st: return None
        mon = mss.mss().monitors[1]; k = mon["width"] / st["sw"]
        x0, x1 = sorted((st["x0"], st["x1"])); y0, y1 = sorted((st["y0"], st["y1"]))
        side = int(min(x1 - x0, y1 - y0) * k)
        if side < 80: return None
        return {"left": mon["left"] + int(x0 * k), "top": mon["top"] + int(y0 * k), "width": side, "height": side}

    def live_event(self, kind, d):
        if kind == "status":
            self.lsub.config(text=d)
            if d.startswith("Error"):
                self.status(d); messagebox.showerror("Live coach stopped", d)
                if self.live_stop: self.live_stop.set(); self.live_stop = None
                self.live_btn.config(text="Start live coach (select board)")
        elif kind == "reset":
            self.lbig.config(text="New game", fg=FG); self.lsub.config(text=d)
            self.llog.config(state="normal"); self.llog.delete("1.0", "end"); self.llog.config(state="disabled")
        else:
            self.lbig.config(text=d["label"], fg=COLORS[d["label"]])
            self.lsub.config(text=f"{d['side']} played {d['san']}   |   eval {d['eval']}   |   "
                                  f"engine best: {d['best']}   |   win% lost: {d['loss']:.1f}")
            self.llog.config(state="normal")
            self.llog.insert("end", f"{d['num']}.{'' if d['side'] == 'White' else '..'}{d['san']:<8} {d['label']}\n", d["label"])
            self.llog.see("end"); self.llog.config(state="disabled")

    # ---------------------------------------------------------------- settings tab
    def build_settings(self):
        f = self.t_set = self.tab("Settings")
        box = ttk.Frame(f); box.pack(anchor="nw", padx=20, pady=20)
        self.v_user = tk.StringVar(value=self.cfg["username"]); self.v_sf = tk.StringVar(value=self.cfg["stockfish"])
        self.v_time = tk.StringVar(value=str(self.cfg["time"])); self.v_months = tk.StringVar(value=str(self.cfg["months"]))
        ttk.Label(box, text="chess.com account", font=("Helvetica", 14, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(box, text="Username (public data only, no password needed)").grid(row=1, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.v_user, width=28).grid(row=2, column=0, sticky="w")
        ttk.Button(box, text="Connect", command=self.connect).grid(row=2, column=1, padx=8)
        self.acct = ttk.Label(box, text="", font=("Helvetica", 11)); self.acct.grid(row=3, column=0, columnspan=3, sticky="w", pady=4)
        ttk.Label(box, text="Engine", font=("Helvetica", 14, "bold")).grid(row=4, column=0, sticky="w", pady=(18, 0))
        ttk.Entry(box, textvariable=self.v_sf, width=50).grid(row=5, column=0, sticky="w")
        ttk.Button(box, text="Browse", command=lambda: self.v_sf.set(filedialog.askopenfilename() or self.v_sf.get())).grid(row=5, column=1, padx=8)
        ttk.Button(box, text="Get Stockfish", command=lambda: webbrowser.open("https://stockfishchess.org/download/")).grid(row=5, column=2)
        ttk.Button(box, text="Test engine", command=lambda: (self.save_cfg(), self.test_engine())).grid(row=5, column=3, padx=8)
        ttk.Label(box, text="Seconds per position (higher = more accurate, slower)").grid(row=6, column=0, sticky="w", pady=(12, 0))
        ttk.Entry(box, textvariable=self.v_time, width=8).grid(row=7, column=0, sticky="w")
        ttk.Label(box, text="Months of games to sync").grid(row=8, column=0, sticky="w", pady=(12, 0))
        ttk.Entry(box, textvariable=self.v_months, width=8).grid(row=9, column=0, sticky="w")
        ttk.Button(box, text="Save settings", command=self.save_cfg).grid(row=10, column=0, sticky="w", pady=18)
        if self.cfg["username"]: self.connect(quiet=True)

    def save_cfg(self):
        try: self.cfg.update(username=self.v_user.get().strip(), stockfish=self.v_sf.get().strip(),
                             time=float(self.v_time.get()), months=int(self.v_months.get()))
        except ValueError: return self.status("Time must be a number and months a whole number.")
        json.dump(self.cfg, open(CFG_PATH, "w")); self.status("Settings saved.")

    def connect(self, quiet=False):
        u = self.v_user.get().strip()
        if not u: return
        self.save_cfg()

        def job():
            try:
                p = api(f"https://api.chess.com/pub/player/{u.lower()}")
                s = api(f"https://api.chess.com/pub/player/{u.lower()}/stats")
                r = lambda k: s.get(k, {}).get("last", {}).get("rating", "-")
                txt = (f"Connected as {p.get('username', u)}   |   Rapid {r('chess_rapid')}  "
                       f"Blitz {r('chess_blitz')}  Bullet {r('chess_bullet')}")
                self.ui(lambda: (self.acct.config(text=txt), None if quiet else self.sync()))
            except Exception:
                self.ui(lambda: self.acct.config(text="Could not find that chess.com user (or you're offline)."))
        threading.Thread(target=job, daemon=True).start()


if __name__ == "__main__":
    App()
