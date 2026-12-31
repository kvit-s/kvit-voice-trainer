"""Local setup window for the packaged trainer. Tk and asyncio share the main thread."""

from __future__ import annotations

import asyncio
import json
import logging
import struct
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, ttk

import show_settings
import trainer_pair
from trainer_link import pairing, shows, training
from trainer_link import updates as new_versions

_LOGGER = logging.getLogger(__name__)

# A package has the icon beside this file; the repository has it with the installer.
ICONS = (Path(__file__).with_name("trainer.ico"),
         Path(__file__).with_name("trainer") / "windows/trainer.ico")
# Each colour by what it is for. The window follows the computer's light or dark setting.
LIGHT = {"page": "#ffffff", "ink": "#152e39", "muted": "#4d6570", "accent": "#006a60",
         "error": "#a52b30", "panel": "#f1f6f5", "header": "#152e39", "title": "#ffffff",
         "subtitle": "#c0d5dc", "field": "#ffffff", "border": "#9aa9ae",
         "button": "#e1f4ec", "button over": "#cde7df", "trough": "#e1f4ec",
         "primary": "#006a60", "primary over": "#005348", "primary text": "#ffffff",
         "off": "#dfe8e7", "off text": "#53686e"}
DARK = {"page": "#18242b", "ink": "#e6eef1", "muted": "#a9bcc4", "accent": "#74d9b8",
        "error": "#ffa3a3", "panel": "#21313a", "header": "#0f191f", "title": "#ffffff",
        "subtitle": "#a9bcc4", "field": "#101a20", "border": "#5b707a",
        "button": "#263d44", "button over": "#30505a", "trough": "#30454d",
        "primary": "#00796b", "primary over": "#00685c", "primary text": "#ffffff",
        "off": "#2a3a42", "off text": "#93a7af"}
STAGES = ("Connect", "Select room", "Train")
STEPS = ["Reading terms from Home Assistant…"]
for i in range(1, 5):
    STEPS.extend([f"Creating practice speech, set {i} of 4…",
                  f"Processing speech, set {i} of 4…"])
STEPS.extend(["Training the voice model…", "Saving and checking the voice model…"])


CANNOT_PAIR = "Can't start pairing. Close any other copy of the trainer and open it again."
NOT_TERMS = "This file has no saved terms. Select another file."


def icon_images(root):
    """The PNG pictures inside trainer.ico, largest first, as Tk reads them."""
    data = next(path for path in ICONS if path.is_file()).read_bytes()
    entries = [struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
               for i in range(struct.unpack_from("<H", data, 4)[0])]
    entries.sort(key=lambda entry: entry[6], reverse=True)
    return [tk.PhotoImage(master=root, data=data[start:start + size])
            for *_, size, start in entries]


def show_icon(root):
    """Replace Tk's feather. A Mac shows the application's own icon already."""
    if sys.platform == "darwin":
        return
    try:
        root.iconphoto(True, *icon_images(root))
    except (OSError, StopIteration, struct.error, tk.TclError) as error:
        print(f"The window has no icon ({error}).", file=sys.stderr)


def system_is_dark(root):
    """Whether the computer is set to dark; False when it doesn't say."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Software\\Microsoft\\Windows"
                                "\\CurrentVersion\\Themes\\Personalize") as key:
                return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        except OSError:
            return False
    if sys.platform == "darwin":
        try:
            return bool(root.tk.getboolean(
                root.tk.call("tk::unsupported::MacWindowStyle", "isdark", root)))
        except (tk.TclError, ValueError):
            return False
    try:
        said = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                              capture_output=True, text=True, timeout=2)
        return "prefer-dark" in said.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def dark_title_bar(root, dark):
    """Windows draws the title bar, and keeps it light unless told otherwise."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    root.update_idletasks()
    value = ctypes.c_int(dark)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(     # 20 is DWMWA_USE_IMMERSIVE_DARK_MODE
        wintypes.HWND(int(root.wm_frame(), 16)), 20, ctypes.byref(value), ctypes.sizeof(value))


class Unusable(ValueError):
    """Terms that can't be trained on; its text is for the window."""


def counted(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


class Window:
    def __init__(self, root, options):
        self.root, self.options = root, options
        self.store = self.device = self.job = self.task = self.listener = None
        self.trainings = {}
        self.updates = trainer_pair.updates_for(options)
        self.reports = trainer_pair.reports_here()
        self.opening = self.question = None
        self.closed = False
        self.page = ""
        self.connection = "Starting the trainer…"
        self.waiting = None
        self.root.title("Kvit Voice Trainer")
        show_icon(root)
        self.dark = system_is_dark(root)
        self.colors = DARK if self.dark else LIGHT
        self.paint(root, bg="page")
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.family = font.nametofont("TkDefaultFont").actual("family")
        self.width = max(590, font.Font(family=self.family, size=11).measure("0") * 62)
        self.wrap = self.width - 80
        self.style()
        self.header()
        self.body = self.frame(root, "page")
        self.body.pack(fill="both", expand=True, padx=36, pady=(22, 28))
        self.connect()
        self.root.update_idletasks()
        root.minsize(self.width, root.winfo_reqheight())
        root.resizable(False, False)
        dark_title_bar(root, self.dark)

    def paint(self, widget, **roles):
        """Color *widget*, and remember what each color is for, for when the setting changes."""
        widget.roles = {**getattr(widget, "roles", {}), **roles}
        widget.configure(**{option: self.colors[role] for option, role in roles.items()})
        return widget

    def frame(self, parent, role):
        return self.paint(tk.Frame(parent), bg=role)

    def follow_system(self):
        """Change the colors when the computer's setting has changed."""
        dark = system_is_dark(self.root)
        if dark == self.dark:
            return
        self.dark, self.colors = dark, DARK if dark else LIGHT
        self.style()
        widgets = [self.root]
        for widget in widgets:
            widgets += widget.winfo_children()
            if hasattr(widget, "roles"):
                self.paint(widget, **widget.roles)
            elif isinstance(widget, ttk.Combobox):
                self.color_list(widget)
        dark_title_bar(self.root, dark)

    def color_list(self, box):
        """The list a combobox opens is an ordinary Tk one, which ttk's styles don't reach."""
        opened = self.root.tk.call("ttk::combobox::PopdownWindow", box)
        self.root.tk.call(f"{opened}.f.l", "configure", "-background", self.colors["field"],
                          "-foreground", self.colors["ink"],
                          "-selectbackground", self.colors["primary"],
                          "-selectforeground", self.colors["primary text"])

    def combobox(self, parent, **kw):
        box = ttk.Combobox(parent, state="readonly", **kw)
        self.color_list(box)
        return box

    def style(self):
        c = self.colors
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(self.family, 11), background=c["page"], foreground=c["ink"])
        style.configure("TButton", background=c["button"], foreground=c["accent"],
                        padding=(15, 10), borderwidth=0, font=(self.family, 11, "bold"))
        style.map("TButton", background=[("disabled", c["off"]), ("active", c["button over"])],
                  foreground=[("disabled", c["off text"])])
        style.configure("Primary.TButton", background=c["primary"], foreground=c["primary text"])
        style.map("Primary.TButton",
                  background=[("disabled", c["off"]), ("active", c["primary over"])],
                  foreground=[("disabled", c["off text"])])
        for field in ("TEntry", "TCombobox"):
            style.configure(field, fieldbackground=c["field"], foreground=c["ink"],
                            insertcolor=c["ink"], bordercolor=c["border"],
                            lightcolor=c["field"], darkcolor=c["field"],
                            selectbackground=c["primary"], selectforeground=c["primary text"])
            style.map(field, bordercolor=[("focus", c["accent"])], lightcolor=[], darkcolor=[],
                      fieldbackground=[("disabled", c["off"]), ("readonly", c["field"])],
                      foreground=[("disabled", c["off text"])])
        style.configure("TCombobox", padding=7, arrowsize=16, arrowcolor=c["ink"],
                        background=c["button"])
        style.map("TCombobox", background=[("active", c["button over"])],
                  selectbackground=[("readonly", c["field"])],
                  selectforeground=[("readonly", c["ink"])])
        style.configure("TCheckbutton", background=c["page"], foreground=c["ink"],
                        indicatorbackground=c["field"], indicatorforeground=c["accent"],
                        upperbordercolor=c["border"], lowerbordercolor=c["border"])
        style.map("TCheckbutton", background=[("active", c["page"])],
                  indicatorbackground=[("active", c["button"])])
        style.configure("Horizontal.TProgressbar", background=c["accent"],
                        troughcolor=c["trough"], bordercolor=c["trough"], borderwidth=0,
                        lightcolor=c["accent"], darkcolor=c["accent"])

    def label(self, parent, text, size=11, color="ink", bold=False, **kw):
        made = tk.Label(parent, text=text, font=(self.family, size, "bold" if bold else "normal"),
                        anchor="w", justify="left", bd=0, **kw)
        return self.paint(made, bg=parent.roles["bg"], fg=color)

    def header(self):
        bar = self.frame(self.root, "header")
        bar.pack(fill="x")
        logo = self.paint(tk.Canvas(bar, width=36, height=36, highlightthickness=0), bg="header")
        for i, height in enumerate([5, 15, 27, 13, 20, 7]):
            x = 3 + 6 * i
            logo.create_line(x, 18 - height / 2, x, 18 + height / 2,
                             fill="#78e5bf", width=3, capstyle="round")
        logo.pack(side="left", padx=(34, 12), pady=13)
        self.label(bar, "Kvit Voice Trainer", 15, "title", True).pack(side="left")
        self.label(bar, "Echo Show", 10, "subtitle").pack(side="right", padx=36)
        row = self.frame(self.root, "panel")
        row.pack(fill="x")
        self.tabs = []
        for i, name in enumerate(STAGES):
            tab = self.label(row, f"{i + 1}   {name}", 10, bold=True)
            tab.pack(side="left", expand=True, pady=13)
            self.tabs.append(tab)

    def heading(self, page, stage, title, detail):
        self.page = page
        self.drop_question()
        self.root.unbind("<Return>")
        for child in self.body.winfo_children():
            child.destroy()
        for i, tab in enumerate(self.tabs):
            self.paint(tab, fg="accent" if i <= stage else "muted")
            tab.configure(text=f"{'✓' if i < stage else i + 1}   {STAGES[i]}")
        self.label(self.body, title, 19, bold=True).pack(anchor="w")
        self.label(self.body, detail, color="muted", wraplength=self.wrap).pack(
            anchor="w", pady=(6, 20))

    def actions(self, text, command, secondary, other):
        row = self.frame(self.body, "page")
        row.pack(fill="x", side="bottom", pady=(20, 0))
        self.primary = ttk.Button(row, text=text, command=command, style="Primary.TButton")
        self.primary.pack(side="right")
        self.secondary = ttk.Button(row, text=secondary, command=other)
        self.secondary.pack(side="left")

    def connect(self):
        self.device = self.job = None
        self.heading("connect", 0, "Connect your Echo Show",
                     "On the Echo Show, open Settings → Trainer and enter its code here. "
                     "Use the same network for both."
                     + (" If Windows asks about network access, select Allow."
                        if sys.platform == "win32" else ""))
        self.label(self.body, "Pairing code", bold=True).pack(anchor="w")
        self.code = ttk.Entry(self.body, font=("Courier", 19, "bold"), width=17)
        self.code.pack(fill="x", ipady=6, pady=(6, 10))
        self.code.focus_set()
        self.pick = self.combobox(self.body)
        self.waiting = None
        self.status = self.label(self.body, self.connection, 10, "muted", wraplength=self.wrap)
        self.status.pack(anchor="w")
        self.update_panel()
        self.report_panel()
        self.actions("Pair", self.pair, "Open saved terms…", self.open_file)
        self.primary.state(["disabled"])
        self.root.bind("<Return>", lambda _: self.pair())

    def update_panel(self):
        """New versions of the Echo Show's app, which a paired one can get from this computer."""
        _, self.update_button, self.update_line = self.panel(
            "Echo Show updates", "Open update file…", self.open_update, 22)
        self.refresh_updates()

    def panel(self, title, button, command, above):
        """A box with a title, a line that says how it stands, and a button beside them."""
        panel = self.frame(self.body, "panel")
        panel.pack(fill="x", pady=(above, 0))
        button = ttk.Button(panel, text=button, command=command)
        button.pack(side="right", padx=(12, 14), pady=14)
        words = self.frame(panel, "panel")
        words.pack(side="left", fill="both", expand=True, padx=(16, 0), pady=12)
        self.label(words, title, bold=True).pack(anchor="w")
        width = self.wrap - button.winfo_reqwidth() - 42
        line = self.label(words, "", 10, "muted", wraplength=width, height=2)
        line.configure(anchor="nw")
        line.pack(anchor="w", pady=(3, 0))
        return panel, button, line

    def report_panel(self):
        """A file about a paired Echo Show for whoever helps with it; nothing to ask without one."""
        self.report_box, self.report_button, self.report_line = self.panel(
            "Problem report", "Save problem report…", self.save_report, 10)
        self.refresh_report()

    def refresh_report(self):
        paired = bool(self.store and self.store.adopted())
        if paired != bool(self.report_box.winfo_manager()):
            if paired:
                self.report_box.pack(after=self.update_line.master.master, fill="x", pady=(10, 0))
            else:
                self.report_box.pack_forget()
        self.report_button.configure(
            text="Cancel" if self.reports.open else "Save problem report…")
        self.report_line.configure(text=self.reports.line or "For help with an Echo Show")
        self.paint(self.report_line, fg=self.reports.role)

    def save_report(self):
        if self.reports.open:
            self.reports.cancel()
        else:
            path = filedialog.asksaveasfilename(
                title="Save problem report", defaultextension=".txt",
                initialfile=f"echo-show-report-{time.strftime('%Y-%m-%d')}.txt",
                filetypes=[("Text file", "*.txt")])
            if not path:
                return
            try:
                self.reports.start(Path(path), self.store.adopted(), self.trainings)
            except OSError as error:
                _LOGGER.warning("the problem report could not be written: %s", error)
                self.reports.line = "Couldn't save the report. Select another folder."
                self.reports.role = "error"
        self.refresh_report()

    def refresh_updates(self):
        self.update_line.configure(text=self.updates.line)
        self.paint(self.update_line, fg=self.updates.role)

    def open_update(self):
        path = filedialog.askopenfilename(
            title="Open update file",
            filetypes=[("Echo Show update", "*.zip latest.json"), ("All files", "*")])
        if path and not self.opening:
            self.update_button.state(["disabled"])
            self.opening = asyncio.create_task(self.read_update(Path(path)))

    async def read_update(self, path):
        try:
            await asyncio.to_thread(self.updates.open_file, path)
        except new_versions.Wrong as error:
            self.updates.line, self.updates.role = str(error), "error"
        finally:
            self.opening = None
            if self.page == "connect":
                self.update_button.state(["!disabled"])
                self.refresh_updates()

    def say(self, text, color):
        self.status.configure(text=text)
        self.paint(self.status, fg=color)

    async def listen(self):
        async with trainer_pair.session(self.options, self.trainings, self.names_received,
                                        self.asked, self.accept_names,
                                        self.updates, self.reports) as (store, announced):
            self.store = store
            self.connection = ("Waiting for your Echo Show…" if announced or self.options.no_announce
                               else "Can't search the network. Check the connection, "
                               "then open the trainer again.")
            while True:
                self.reports.tick()
                if self.page == "connect":
                    self.refresh_updates()
                    self.refresh_report()
                    if not self.task:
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
            self.say("Echo Show found. Enter its code." if len(ids) == 1
                     else "Select the Echo Show that has this code", "accent")
            self.primary.state(["!disabled"])
        else:
            self.pick.pack_forget()
            text = self.connection
            if self.store.adopted():
                text += " Already paired? Tap Train again on the Echo Show."
            self.say(text, "muted")
            self.primary.state(["disabled"])

    def pair(self):
        if self.task or not self.waiting:
            return
        code = self.code.get().strip()
        if not pairing.valid_code(code):
            self.say("Enter the 10-character code from the Echo Show", "error")
            return
        self.device = self.waiting[self.pick.current()]
        self.code.delete(0, "end")
        self.code.state(["disabled"])
        self.primary.state(["disabled"])
        self.secondary.state(["disabled"])
        self.pick.state(["disabled"])
        self.say("Checking the code…", "accent")
        self.task = asyncio.create_task(self.submit(self.device, code))

    async def submit(self, device, code):
        result = await self.store.submit_code(device, code, device)
        if self.page != "connect":
            return  # The names can arrive before the pairing task resumes.
        if result.adopted:
            self.heading("paired", 0, "Echo Show paired", "Waiting for terms from the Echo Show… "
                         "If none arrive, check that the Echo Show is signed in to Home Assistant.")
            self.actions("Back", self.connect, "Close", self.close)
        else:
            self.device = None
            self.code.state(["!disabled"])
            self.pick.state(["!disabled"])
            self.primary.state(["!disabled"])
            self.secondary.state(["!disabled"])
            self.say(result.describe(), "error")
            self.code.focus_set()

    def accept_names(self, device):
        return self.page in ("connect", "paired") and self.device in (None, device)

    def names_received(self, device, folder):
        self.device = device
        self.job = training.Training(folder, trainer_pair.train_command(self.options),
                                     trainer_pair.train_options(self.options))
        self.trainings[device] = self.job
        self.job.state, self.job.step = training.TRAINING, "Selecting the room"
        try:
            room = json.loads((folder / "show.json").read_text())["room"]
            self.choose_room(json.loads((folder / "names.json").read_text()), room)
        except Unusable as error:
            self.job._failed(str(error))
            self.problem(str(error))
        except (OSError, KeyError, TypeError, AttributeError, ValueError):
            _LOGGER.exception("the terms could not be read")
            self.job._failed("Couldn't read the terms. Tap Train again on the Echo Show.")
            self.problem(self.job.reason)

    def open_file(self):
        path = filedialog.askopenfilename(title="Open saved terms",
                                          filetypes=[("Saved terms", "*.json")])
        if not path:
            return
        try:
            data = Path(path).read_bytes()
            names = json.loads(data)
            if not isinstance(names, dict) or any(
                    not isinstance(names.get(key), kind) for key, kind in shows.PARTS.items()):
                raise Unusable(NOT_TERMS)
            folder = self.options.state / "manual"
            folder.mkdir(parents=True, exist_ok=True)
            shows.write_atomic(folder / "names.json", data)
            self.job = training.Training(folder, trainer_pair.train_command(self.options),
                                         trainer_pair.train_options(self.options))
            self.choose_room(names, "")
        except Unusable as error:
            self.problem(str(error))
        except (OSError, KeyError, TypeError, AttributeError, ValueError):
            _LOGGER.exception("%s could not be read", path)
            self.problem(NOT_TERMS)

    def choose_room(self, names, room):
        self.house = show_settings.build(names)
        self.areas = sorted(self.house.areas, key=self.house.areas.get)
        if not self.areas:
            raise Unusable("Home Assistant has no rooms. Add one, then tap Train again on the "
                           "Echo Show.")
        self.heading("room", 1, "Which room is the Echo Show in?",
                     "“Turn on the light” means the light in this room.")
        labels = {a["area_id"]: a["name"] for a in names["areas"]}
        self.room = self.combobox(self.body, values=[labels[key] for key in self.areas],
                                  font=(self.family, 12))
        self.room.current(self.areas.index(room) if room in self.areas else 0)
        self.room.pack(fill="x")
        self.room.bind("<<ComboboxSelected>>", self.preview)
        self.local = tk.BooleanVar(value=self.options.room_only)
        ttk.Checkbutton(self.body, text="Only control devices in this room", variable=self.local,
                        command=self.preview).pack(anchor="w", pady=(12, 15))
        self.summary = self.label(self.body, "", 10, "accent", True)
        self.summary.pack(anchor="w")
        self.names = self.paint(
            tk.Text(self.body, height=5, width=1, wrap="word", font=(self.family, 10), bd=0,
                    padx=12, pady=10, highlightthickness=0), bg="panel", fg="ink")
        self.names.pack(fill="x", pady=(6, 8))
        self.preview()
        destination = ("The Echo Show then downloads the voice model and restarts."
                       if self.device else "The voice model is then saved on this computer.")
        self.label(self.body, "Training can take over an hour. " + destination, 10, "muted",
                   wraplength=self.wrap).pack(anchor="w")
        self.actions("Start training", self.train, "Back", self.back)

    def preview(self, event=None):
        room = self.areas[self.room.current()]
        devices, _ = show_settings.devices_for(self.house, room, self.local.get())
        lists = show_settings.lists_for(self.house)
        scenes, _ = show_settings.scenes_for(self.house, room, self.local.get())
        counts = [counted(len(devices), "device"), counted(len(lists), "list")]
        if scenes:
            counts.insert(1, "1 scene or script" if len(scenes) == 1
                          else f"{len(scenes)} scenes and scripts")
        self.summary.configure(text=" · ".join(counts))
        self.names.configure(state="normal")
        self.names.delete("1.0", "end")
        self.names.insert("end", "\n".join(
            ", ".join(names) for names in (devices, scenes, lists) if names))
        self.names.configure(state="disabled")

    def back(self):
        if self.job and self.job.state == training.TRAINING:
            self.job._failed("Training canceled on the computer.")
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
                     "Keep this window open.")
        self.stage = self.label(self.body, "Starting…", bold=True, wraplength=self.wrap)
        self.stage.pack(anchor="w")
        self.progress = ttk.Progressbar(self.body, maximum=training.STEPS, length=self.wrap)
        self.progress.pack(fill="x", pady=(12, 10))
        self.count = self.label(self.body, "", 10, "muted")
        self.count.pack(anchor="w")
        self.started = time.monotonic()
        self.task = asyncio.create_task(self.run_training(room))
        ttk.Button(self.body, text="Stop training…", command=self.stop).pack(anchor="e", pady=(24, 0))

    async def run_training(self, room):
        if not await self.job.run(room):
            self.problem(self.job.reason, self.job.details)
        elif not self.device:
            self.complete("Voice model saved", f"It's in {self.job.folder / 'work'}.")
        else:
            self.heading("transfer", 2, "Sending the voice model to the Echo Show",
                         "Keep this window open. The Echo Show restarts when it has the model.")
            self.actions("Close", self.close, "Back", self.connect)

    def asked(self, device, have):
        if (self.page == "transfer" and device == self.device and self.job.result
                and have == self.job.result["version"]):
            self.complete("Your Echo Show is ready", "Try a voice command.")

    def complete(self, title, message):
        self.heading("complete", 3, title, message)
        self.actions("Close", self.close, "Set up another Echo Show", self.connect)

    def problem(self, reason, details=""):
        """A page with what went wrong as its title, what to do about it under it, and the
        training script's last lines behind a button."""
        title, _, advice = reason.partition(". ")
        self.heading("error", 0, title.rstrip("."), advice)
        if details:
            lines = self.paint(
                tk.Text(self.body, height=min(10, details.count("\n") + 2), width=1, wrap="word",
                        font=(self.family, 10), bd=0, padx=12, pady=10, highlightthickness=0),
                bg="panel", fg="ink")
            lines.insert("end", details)
            lines.configure(state="disabled")

            def show():
                shown = bool(lines.winfo_manager())
                more.configure(text="Show details" if shown else "Hide details")
                lines.pack_forget() if shown else lines.pack(fill="x", pady=(12, 0))
            more = ttk.Button(self.body, text="Show details", command=show)
            more.pack(anchor="w")
        self.actions("Try again", self.connect, "Close", self.close)

    def ask(self, title, detail, yes, action, no):
        """A question with its own two buttons, which Tk's ready-made one can't have.

        It doesn't wait for the answer: the training goes on behind it, and when that
        moves the window to another page, the question goes too.
        """
        self.drop_question()
        box = self.question = self.paint(tk.Toplevel(self.root), bg="page")
        box.title("Kvit Voice Trainer")
        box.transient(self.root)
        box.resizable(False, False)
        box.protocol("WM_DELETE_WINDOW", self.drop_question)
        box.bind("<Escape>", lambda _: self.drop_question())
        self.label(box, title, 15, bold=True).pack(anchor="w", padx=28, pady=(24, 0))
        self.label(box, detail, color="muted").pack(anchor="w", padx=28, pady=(6, 20))
        row = self.frame(box, "page")
        row.pack(fill="x", padx=28, pady=(0, 24))

        def agreed():
            self.drop_question()
            action()
        keep = ttk.Button(row, text=no, command=self.drop_question, style="Primary.TButton")
        keep.pack(side="right")
        ttk.Button(row, text=yes, command=agreed).pack(side="right", padx=(0, 12))
        box.update_idletasks()
        box.geometry(f"+{self.root.winfo_rootx() + (self.root.winfo_width() - box.winfo_reqwidth()) // 2}"
                     f"+{self.root.winfo_rooty() + 120}")
        dark_title_bar(box, self.dark)
        box.grab_set()
        keep.focus_set()

    def drop_question(self):
        if self.question is not None:
            self.question.destroy()
            self.question = None

    def stop(self):
        if self.task:
            self.ask("Stop training?", "The progress so far is lost.", "Stop training",
                     lambda: self.task and self.task.cancel(), "Keep training")

    def close(self):
        def end():
            self.closed = True
        if self.page == "training":
            self.ask("Stop training and close?", "The progress so far is lost.",
                     "Stop and close", end, "Keep training")
        else:
            end()

    async def run(self):
        self.listener = asyncio.create_task(self.listen())
        looked = time.monotonic()
        try:
            while not self.closed:
                self.root.update()
                # Asking costs a program's start on Linux, so there it is asked at the start only.
                if sys.platform in ("win32", "darwin") and time.monotonic() - looked > 1:
                    looked = time.monotonic()
                    self.follow_system()
                if self.listener.done():
                    if self.connection != CANNOT_PAIR:
                        _LOGGER.error("pairing stopped", exc_info=self.listener.exception())
                    self.connection = CANNOT_PAIR
                    if self.page == "connect":
                        self.say(self.connection, "error")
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
            tasks = [t for t in (self.task, self.listener, self.opening) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.root.destroy()


def main(options):
    if sys.stderr:      # pythonw has none
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        root = tk.Tk()
    except tk.TclError as error:
        print(f"Could not open the setup window ({error}). Use --pair in a terminal.", file=sys.stderr)
        return 1
    asyncio.run(Window(root, options).run())
    return 0
