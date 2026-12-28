"""Local setup window for the packaged trainer. Tk and asyncio share the main thread."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

import show_settings
import trainer_pair
from trainer_link import pairing, shows, training

INK = "#152e39"
TEAL = "#006a60"
MUTED = "#4d6570"
MINT = "#e1f4ec"
WHITE = "#ffffff"
ERROR = "#a52b30"
STAGES = ("Connect", "Choose room", "Train")
STEPS = ["Reading Home Assistant names"]
for i in range(1, 5):
    STEPS.extend([f"Creating practice speech · set {i} of 4",
                  f"Processing speech · set {i} of 4"])
STEPS.extend(["Training the recogniser", "Saving and checking the model"])


class Window:
    def __init__(self, root, options):
        self.root, self.options = root, options
        self.store = self.device = self.job = self.task = self.listener = None
        self.trainings = {}
        self.closed = False
        self.page = ""
        self.connection = "Starting the trainer…"
        self.waiting = None
        self.root.title("Kvit Voice Trainer")
        self.root.configure(bg=WHITE)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.family = font.nametofont("TkDefaultFont").actual("family")
        self.width = max(590, font.Font(family=self.family, size=11).measure("0") * 62)
        self.wrap = self.width - 80
        self.style()
        self.header()
        self.body = tk.Frame(root, bg=WHITE)
        self.body.pack(fill="both", expand=True, padx=36, pady=(22, 28))
        self.connect()
        self.root.update_idletasks()
        root.minsize(self.width, root.winfo_reqheight())
        root.resizable(False, False)

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(self.family, 11), background=WHITE, foreground=INK)
        style.configure("TButton", background=MINT, foreground=TEAL, padding=(15, 10),
                        borderwidth=0, font=(self.family, 11, "bold"))
        style.map("TButton", background=[("active", "#cde7df")])
        style.configure("Primary.TButton", background=TEAL, foreground=WHITE)
        style.map("Primary.TButton", background=[("disabled", "#dfe8e7"), ("active", "#005348")],
                  foreground=[("disabled", "#566c72")])
        style.configure("TCombobox", padding=7, arrowsize=16)
        style.map("TCombobox", fieldbackground=[("readonly", WHITE)])
        style.configure("TCheckbutton", background=WHITE)
        style.configure("Horizontal.TProgressbar", background=TEAL, troughcolor=MINT,
                        borderwidth=0, lightcolor=TEAL, darkcolor=TEAL)

    def label(self, parent, text, size=11, color=INK, bold=False, **kw):
        return tk.Label(parent, text=text, bg=parent["bg"], fg=color,
                        font=(self.family, size, "bold" if bold else "normal"),
                        anchor="w", justify="left", bd=0, **kw)

    def header(self):
        bar = tk.Frame(self.root, bg=INK)
        bar.pack(fill="x")
        logo = tk.Canvas(bar, width=36, height=36, bg=INK, highlightthickness=0)
        for i, height in enumerate([5, 15, 27, 13, 20, 7]):
            x = 3 + 6 * i
            logo.create_line(x, 18 - height / 2, x, 18 + height / 2,
                             fill="#78e5bf", width=3, capstyle="round")
        logo.pack(side="left", padx=(34, 12), pady=13)
        self.label(bar, "Kvit Voice Trainer", 15, WHITE, True).pack(side="left")
        self.label(bar, "Echo Show", 10, "#c0d5dc").pack(side="right", padx=36)
        row = tk.Frame(self.root, bg="#f1f6f5")
        row.pack(fill="x")
        self.tabs = []
        for i, name in enumerate(STAGES):
            tab = self.label(row, f"{i + 1}   {name}", 10, bold=True)
            tab.pack(side="left", expand=True, pady=13)
            self.tabs.append(tab)

    def heading(self, page, stage, title, detail):
        self.page = page
        self.root.unbind("<Return>")
        for child in self.body.winfo_children():
            child.destroy()
        for i, tab in enumerate(self.tabs):
            tab.configure(fg=TEAL if i <= stage else MUTED,
                          text=f"{'✓' if i < stage else i + 1}   {STAGES[i]}")
        self.label(self.body, title, 19, bold=True).pack(anchor="w")
        self.label(self.body, detail, color=MUTED, wraplength=self.wrap).pack(
            anchor="w", pady=(6, 20))

    def actions(self, text, command, secondary, other):
        row = tk.Frame(self.body, bg=WHITE)
        row.pack(fill="x", side="bottom", pady=(20, 0))
        self.primary = ttk.Button(row, text=text, command=command, style="Primary.TButton")
        self.primary.pack(side="right")
        self.secondary = ttk.Button(row, text=secondary, command=other)
        self.secondary.pack(side="left")

    def connect(self):
        self.device = self.job = None
        self.heading("connect", 0, "Connect your Echo Show",
                     "On the Show, open Settings → Trainer. Keep that page open and enter the "
                     "10-character code below. Both devices need to be on the same network.")
        self.label(self.body, "Pairing code", bold=True).pack(anchor="w")
        self.code = ttk.Entry(self.body, font=("Courier", 19, "bold"), width=17)
        self.code.pack(fill="x", ipady=6, pady=(6, 10))
        self.code.focus_set()
        self.pick = ttk.Combobox(self.body, state="readonly")
        self.waiting = None
        self.status = self.label(self.body, self.connection, 10, MUTED, wraplength=self.wrap)
        self.status.pack(anchor="w")
        self.actions("Pair Show", self.pair, "Open saved names…", self.open_file)
        self.primary.state(["disabled"])
        self.root.bind("<Return>", lambda _: self.pair())

    async def listen(self):
        async with trainer_pair.session(self.options, self.trainings, self.names_received,
                                        self.asked, self.accept_names) as (store, announced):
            self.store = store
            self.connection = ("Waiting for your Show…" if announced or self.options.no_announce
                               else "Network discovery failed. Check your connection and reopen the trainer.")
            while True:
                if self.page == "connect" and not self.task:
                    self.refresh_connections()
                await asyncio.sleep(0.4)

    def refresh_connections(self):
        entries = [e for e in self.store.pending() if e.attested]
        ids = [e.device_id for e in entries]
        if ids == self.waiting:
            return
        self.waiting = ids
        if ids:
            self.pick.configure(values=[f"{e.peer}   ·   {e.device_id[-6:]}" for e in entries])
            self.pick.current(0)
            if len(ids) > 1:
                self.pick.pack(before=self.status, fill="x", pady=(0, 8))
            else:
                self.pick.pack_forget()
            self.status.configure(text=("Show found. Enter the code to pair." if len(ids) == 1
                                        else "Choose the Show that matches the code."), fg=TEAL)
            self.primary.state(["!disabled"])
        else:
            self.pick.pack_forget()
            text = self.connection
            if self.store.adopted():
                text += " If already paired, tap Train again on your Show."
            self.status.configure(text=text, fg=MUTED)
            self.primary.state(["disabled"])

    def pair(self):
        if self.task or not self.waiting:
            return
        code = self.code.get().strip()
        if not pairing.valid_code(code):
            self.status.configure(text="Check the 10 letters and numbers on the Show.", fg=ERROR)
            return
        self.device = self.waiting[self.pick.current()]
        self.code.delete(0, "end")
        self.code.state(["disabled"])
        self.primary.state(["disabled"])
        self.secondary.state(["disabled"])
        self.pick.state(["disabled"])
        self.status.configure(text="Checking the code with your Show…", fg=TEAL)
        self.task = asyncio.create_task(self.submit(self.device, code))

    async def submit(self, device, code):
        result = await self.store.submit_code(device, code, device)
        if self.page != "connect":
            return  # The names can arrive before the pairing task resumes.
        if result.adopted:
            self.heading("paired", 0, "Show paired", "Waiting for your Home Assistant names. "
                         "If the Show can't send them, check its sign-in and tap Train again.")
            self.actions("Back", self.connect, "Close", self.close)
        else:
            self.device = None
            self.code.state(["!disabled"])
            self.pick.state(["!disabled"])
            self.primary.state(["!disabled"])
            self.secondary.state(["!disabled"])
            self.status.configure(text=result.describe().capitalize() + ".", fg=ERROR)
            self.code.focus_set()

    def accept_names(self, device):
        return self.page in ("connect", "paired") and self.device in (None, device)

    def names_received(self, device, folder):
        self.device = device
        self.job = training.Training(folder, trainer_pair.train_command(self.options),
                                     trainer_pair.train_options(self.options))
        self.trainings[device] = self.job
        self.job.state, self.job.step = training.TRAINING, "Choosing the room"
        try:
            room = json.loads((folder / "show.json").read_text())["room"]
            self.choose_room(json.loads((folder / "names.json").read_text()), room)
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as error:
            self.job._failed("Check the Home Assistant rooms and names.")
            self.problem(str(error))

    def open_file(self):
        path = filedialog.askopenfilename(title="Open a Home Assistant snapshot",
                                          filetypes=[("Home Assistant snapshot", "*.json")])
        if not path:
            return
        try:
            data = Path(path).read_bytes()
            names = json.loads(data)
            if not isinstance(names, dict) or any(
                    not isinstance(names.get(key), kind) for key, kind in shows.PARTS.items()):
                raise ValueError("Choose a Home Assistant snapshot from the trainer.")
            folder = self.options.state / "manual"
            folder.mkdir(parents=True, exist_ok=True)
            shows.write_atomic(folder / "names.json", data)
            self.job = training.Training(folder, trainer_pair.train_command(self.options),
                                         trainer_pair.train_options(self.options))
            self.choose_room(names, "")
        except (OSError, KeyError, TypeError, AttributeError, ValueError) as error:
            self.problem(str(error))

    def choose_room(self, names, room):
        self.house = show_settings.build(names)
        self.areas = sorted(self.house.areas, key=self.house.areas.get)
        if not self.areas:
            raise ValueError("Add a room in Home Assistant, then send the names again.")
        self.heading("room", 1, "Where is the Show?",
                     "Choose the room the Show is in so it knows which light or fan you mean.")
        labels = {a["area_id"]: a["name"] for a in names["areas"]}
        self.room = ttk.Combobox(self.body, state="readonly",
                                 values=[labels[key] for key in self.areas], font=(self.family, 12))
        self.room.current(self.areas.index(room) if room in self.areas else 0)
        self.room.pack(fill="x")
        self.room.bind("<<ComboboxSelected>>", self.preview)
        self.local = tk.BooleanVar(value=self.options.room_only)
        ttk.Checkbutton(self.body, text="Only control devices in this room", variable=self.local,
                        command=self.preview).pack(anchor="w", pady=(12, 15))
        self.summary = self.label(self.body, "", 10, TEAL, True)
        self.summary.pack(anchor="w")
        self.names = tk.Text(self.body, height=4, width=1, wrap="word", bg="#f1f6f5", fg=INK,
                             font=(self.family, 10), bd=0, padx=12, pady=10, highlightthickness=0)
        self.names.pack(fill="x", pady=(6, 8))
        self.preview()
        destination = ("The Show will download the model and restart." if self.device
                       else "The model will be saved on this computer.")
        self.label(self.body, "Training can take over an hour. " + destination, 10, MUTED,
                   wraplength=self.wrap).pack(anchor="w")
        self.actions("Start training", self.train, "Back", self.back)

    def preview(self, event=None):
        room = self.areas[self.room.current()]
        devices, _ = show_settings.devices_for(self.house, room, self.local.get())
        lists = show_settings.lists_for(self.house)
        self.summary.configure(text=f"Device names ({len(devices)})    ·    List names ({len(lists)})")
        self.names.configure(state="normal")
        self.names.delete("1.0", "end")
        self.names.insert("end", ", ".join(devices) + "\n" + ", ".join(lists))
        self.names.configure(state="disabled")

    def back(self):
        if self.job and self.job.state == training.TRAINING:
            self.job._failed("Training cancelled on the computer.")
        self.connect()

    def train(self):
        if self.task:
            return
        room = self.areas[self.room.current()]
        if self.local.get() and "--room-only" not in self.job.options:
            self.job.options.append("--room-only")
        elif not self.local.get() and "--room-only" in self.job.options:
            self.job.options.remove("--room-only")
        self.heading("training", 2, "Training for " + self.room.get(),
                     "Keep this window open. Your computer creates the practice commands "
                     "and trains the model locally.")
        self.stage = self.label(self.body, "Starting…", bold=True, wraplength=self.wrap)
        self.stage.pack(anchor="w")
        self.progress = ttk.Progressbar(self.body, maximum=training.STEPS, length=self.wrap)
        self.progress.pack(fill="x", pady=(12, 10))
        self.count = self.label(self.body, "", 10, MUTED)
        self.count.pack(anchor="w")
        self.started = time.monotonic()
        self.task = asyncio.create_task(self.run_training(room))
        ttk.Button(self.body, text="Stop training", command=self.stop).pack(anchor="e", pady=(24, 0))

    async def run_training(self, room):
        if not await self.job.run(room):
            self.problem(self.job.reason)
        elif not self.device:
            self.complete("Files saved", f"Your model and settings are in {self.job.folder / 'work'}.")
        else:
            self.heading("transfer", 2, "Waiting for the Show",
                         "The model is ready. Keep this window open while the Show downloads "
                         "it and restarts. This can take a few minutes.")
            self.actions("Close", self.close, "Back", self.connect)

    def asked(self, device, have):
        if (self.page == "transfer" and device == self.device and self.job.result
                and have == self.job.result["version"]):
            self.complete("Your Show is ready", "The Show confirmed it has the new model. "
                          "You can close the trainer and try a voice command.")

    def complete(self, title, message):
        self.heading("complete", 3, title, message)
        self.actions("Done", self.close, "Set up another Show", self.connect)

    def problem(self, reason):
        self.heading("error", 0, "Setup stopped", reason[-450:])
        self.actions("Try again", self.connect, "Close", self.close)

    def stop(self):
        if self.task and messagebox.askyesno("Stop training?", "Stop this run and return to setup?"):
            self.task.cancel()

    def close(self):
        if self.page != "training" or messagebox.askyesno(
                "Stop training?", "Closing the trainer stops this run. Continue?"):
            self.closed = True

    async def run(self):
        self.listener = asyncio.create_task(self.listen())
        try:
            while not self.closed:
                self.root.update()
                if self.listener.done():
                    self.connection = f"Can't start pairing. {self.listener.exception()}"
                    if self.page == "connect":
                        self.status.configure(text=self.connection, fg=ERROR)
                if self.task and self.task.done():
                    task, self.task = self.task, None
                    if task.cancelled():
                        self.back()
                    elif task.exception():
                        self.problem(str(task.exception()))
                if self.page == "training":
                    n = self.job.done
                    self.stage.configure(text=STEPS[n - 1] if 1 <= n <= len(STEPS) else "Starting…")
                    self.progress["value"] = max(0, n - 1)
                    minutes, seconds = divmod(int(time.monotonic() - self.started), 60)
                    step = f"Step {n} of {training.STEPS}" if n else "Starting"
                    self.count.configure(text=f"{step}    ·    {minutes}:{seconds:02d} elapsed")
                await asyncio.sleep(0.035)
        finally:
            tasks = [t for t in (self.task, self.listener) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.root.destroy()


def main(options):
    try:
        root = tk.Tk()
    except tk.TclError as error:
        print(f"Could not open the setup window ({error}). Use --pair in a terminal.", file=sys.stderr)
        return 1
    asyncio.run(Window(root, options).run())
    return 0
