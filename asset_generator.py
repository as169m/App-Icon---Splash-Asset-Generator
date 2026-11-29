"""
App Icon & Splash Asset Generator (Tkinter + Pillow)

Drop in ONE logo / icon image (ideally 1024x1024 PNG) and export every size
needed for:
  - Expo / React Native  (icon, adaptive-icon, favicon, splash + app.json snippet)
  - iOS                  (full AppIcon.appiconset sizes, no alpha channel)
  - Android              (mipmap launcher + round icons, Play Store 512)
  - Android adaptive     (foreground layers + XML + background colour)
  - Web / PWA            (favicons, apple-touch-icon, android-chrome, .ico)
  - Splash screens       (Expo, Android drawable-port-*, iOS device sizes)

Install:   pip install pillow
Run:       python asset_generator.py
Build EXE: see build_exe.bat
"""

import json
import os
import queue
import subprocess
import sys
import threading
import zipfile
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageTk

try:
    RES = Image.Resampling.LANCZOS
except AttributeError:  # older Pillow
    RES = Image.LANCZOS

# --------------------------------------------------------------------------
# Size tables
# --------------------------------------------------------------------------
IOS_ICONS = [
    ("Icon-App-20x20@1x.png", 20), ("Icon-App-20x20@2x.png", 40), ("Icon-App-20x20@3x.png", 60),
    ("Icon-App-29x29@1x.png", 29), ("Icon-App-29x29@2x.png", 58), ("Icon-App-29x29@3x.png", 87),
    ("Icon-App-40x40@1x.png", 40), ("Icon-App-40x40@2x.png", 80), ("Icon-App-40x40@3x.png", 120),
    ("Icon-App-60x60@2x.png", 120), ("Icon-App-60x60@3x.png", 180),
    ("Icon-App-76x76@1x.png", 76), ("Icon-App-76x76@2x.png", 152),
    ("Icon-App-83.5x83.5@2x.png", 167), ("Icon-App-1024x1024@1x.png", 1024),
]
# (density, legacy launcher px, adaptive layer px)
ANDROID_DENSITIES = [
    ("mdpi", 48, 108), ("hdpi", 72, 162), ("xhdpi", 96, 216),
    ("xxhdpi", 144, 324), ("xxxhdpi", 192, 432),
]
ANDROID_SPLASH = [
    ("mdpi", 320, 470), ("hdpi", 480, 640), ("xhdpi", 720, 960),
    ("xxhdpi", 960, 1440), ("xxxhdpi", 1280, 1920),
]
IOS_SPLASH = [
    ("iphone-1242x2688", 1242, 2688), ("iphone-1170x2532", 1170, 2532),
    ("iphone-828x1792", 828, 1792), ("iphone-750x1334", 750, 1334),
    ("ipad-2048x2732", 2048, 2732),
]
WEB_ICONS = [
    ("favicon-16x16.png", 16), ("favicon-32x32.png", 32), ("favicon-48x48.png", 48),
    ("apple-touch-icon.png", 180), ("android-chrome-192x192.png", 192),
    ("android-chrome-512x512.png", 512),
]
ICO_SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

ADAPTIVE_SAFE = 0.61      # logo share of the 108dp adaptive canvas (66dp safe zone)
IOS_RADIUS = 0.2237       # iOS corner radius ratio (preview only)

TARGETS = [
    ("expo", "Expo assets (icon, adaptive-icon, favicon, splash) + app.json snippet", True),
    ("ios", "iOS app icon set (all sizes, no alpha)", True),
    ("android", "Android launcher icons (+ round) and Play Store 512", True),
    ("adaptive", "Android adaptive icon (foreground layers + XML + colour)", True),
    ("web", "Web / PWA icons + favicon.ico", True),
    ("splash_android", "Android splash images (drawable-port-*)", False),
    ("splash_ios", "iOS splash images (iPhone + iPad sizes)", False),
]


# --------------------------------------------------------------------------
# Image helpers
# --------------------------------------------------------------------------
def hex_to_rgb(value):
    h = value.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"Invalid colour: {value}")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def rgb_to_hex(rgb):
    return "#%02X%02X%02X" % tuple(rgb)


def fit_logo(src, canvas_size, scale):
    """Centre `src` on a transparent canvas, fitting a square box = scale * min side."""
    cw, ch = canvas_size
    box = max(1, int(min(cw, ch) * scale))
    w, h = src.size
    r = min(box / w, box / h)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    logo = src.resize((nw, nh), RES)
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    canvas.paste(logo, ((cw - nw) // 2, (ch - nh) // 2), logo)
    return canvas


def flatten(img, bg):
    base = Image.new("RGBA", img.size, tuple(bg) + (255,))
    base.alpha_composite(img.convert("RGBA"))
    return base.convert("RGB")


def rounded_mask(size, ratio):
    s = size * 4
    m = Image.new("L", (s, s), 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, s - 1, s - 1), radius=int(s * ratio), fill=255)
    return m.resize((size, size), RES)


def circle_mask(size):
    s = size * 4
    m = Image.new("L", (s, s), 0)
    ImageDraw.Draw(m).ellipse((0, 0, s - 1, s - 1), fill=255)
    return m.resize((size, size), RES)


def apply_mask(img, mask):
    out = img.convert("RGBA")
    out.putalpha(mask)
    return out


class Masters:
    """Pre-rendered 1024px masters that every output size is resized from."""

    def __init__(self, src, icon_bg, icon_scale, splash_bg, splash_scale):
        self.src = src
        self.icon_bg = icon_bg
        self.splash_bg = splash_bg
        self.splash_scale = splash_scale
        self.icon = flatten(fit_logo(src, (1024, 1024), icon_scale), icon_bg)          # RGB
        self.fg = fit_logo(src, (1024, 1024), ADAPTIVE_SAFE)                           # RGBA
        self.splash_logo = fit_logo(src, (1024, 1024), 0.8)                            # RGBA

    def splash(self, w, h):
        return flatten(fit_logo(self.src, (w, h), self.splash_scale), self.splash_bg)


# --------------------------------------------------------------------------
# Job builder: list of (relative_path, producer)  producer() -> Image | str
# --------------------------------------------------------------------------
def build_jobs(m, opts):
    jobs = []

    def add(rel, fn):
        jobs.append((rel, fn))

    icon_hex = rgb_to_hex(m.icon_bg)
    splash_hex = rgb_to_hex(m.splash_bg)

    if opts.get("expo"):
        add("expo/icon.png", lambda: m.icon)
        add("expo/adaptive-icon.png", lambda: m.fg)
        add("expo/favicon.png", lambda: m.icon.resize((48, 48), RES))
        add("expo/splash-icon.png", lambda: m.splash_logo)
        add("expo/splash.png", lambda: m.splash(1284, 2778))
        snippet = {
            "expo": {
                "icon": "./assets/icon.png",
                "android": {
                    "adaptiveIcon": {
                        "foregroundImage": "./assets/adaptive-icon.png",
                        "backgroundColor": icon_hex,
                    }
                },
                "web": {"favicon": "./assets/favicon.png"},
                "plugins": [
                    [
                        "expo-splash-screen",
                        {
                            "image": "./assets/splash-icon.png",
                            "imageWidth": 200,
                            "resizeMode": "contain",
                            "backgroundColor": splash_hex,
                        },
                    ]
                ],
            }
        }
        add("expo/app.json.snippet.json", lambda: json.dumps(snippet, indent=2))

    if opts.get("ios"):
        for name, px in IOS_ICONS:
            add(f"ios/AppIcon.appiconset/{name}", lambda px=px: m.icon.resize((px, px), RES))

    if opts.get("android"):
        for dens, px, _ in ANDROID_DENSITIES:
            add(f"android/mipmap-{dens}/ic_launcher.png",
                lambda px=px: m.icon.resize((px, px), RES))
            add(f"android/mipmap-{dens}/ic_launcher_round.png",
                lambda px=px: apply_mask(m.icon.resize((px, px), RES), circle_mask(px)))
        add("android/play-store-512.png", lambda: m.icon.resize((512, 512), RES))

    if opts.get("adaptive"):
        for dens, _, layer in ANDROID_DENSITIES:
            add(f"android/mipmap-{dens}/ic_launcher_foreground.png",
                lambda layer=layer: m.fg.resize((layer, layer), RES))
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@color/ic_launcher_background"/>\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>\n'
            '</adaptive-icon>\n'
        )
        add("android/mipmap-anydpi-v26/ic_launcher.xml", lambda: xml)
        add("android/mipmap-anydpi-v26/ic_launcher_round.xml", lambda: xml)
        colors = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            f'    <color name="ic_launcher_background">{icon_hex}</color>\n'
            "</resources>\n"
        )
        add("android/values/ic_launcher_background.xml", lambda: colors)

    if opts.get("web"):
        for name, px in WEB_ICONS:
            add(f"web/{name}", lambda px=px: m.icon.resize((px, px), RES))
        add("web/favicon.ico", lambda: m.icon.convert("RGBA"))

    if opts.get("splash_android"):
        for dens, w, h in ANDROID_SPLASH:
            add(f"android/drawable-port-{dens}/splash.png", lambda w=w, h=h: m.splash(w, h))

    if opts.get("splash_ios"):
        for name, w, h in IOS_SPLASH:
            add(f"ios/splash/{name}.png", lambda w=w, h=h: m.splash(w, h))

    return jobs


def save_item(path, item):
    if isinstance(item, str):
        with open(path, "w", encoding="utf-8") as f:
            f.write(item)
    elif path.lower().endswith(".ico"):
        item.save(path, format="ICO", sizes=ICO_SIZES)
    else:
        item.save(path, format="PNG", optimize=True)


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
class App(tk.Tk):
    PREVIEW = 150

    def __init__(self):
        super().__init__()
        self.title("App Icon & Splash Generator")
        self.geometry("1040x720")
        self.minsize(960, 660)

        self.src = None
        self.q = queue.Queue()
        self.busy = False
        self._pv_job = None
        self._photos = []

        self.src_var = tk.StringVar()
        self.out_var = tk.StringVar(value=os.path.join(os.path.expanduser("~"), "AppAssets"))
        self.icon_bg = tk.StringVar(value="#FFFFFF")
        self.splash_bg = tk.StringVar(value="#FFFFFF")
        self.icon_scale = tk.IntVar(value=100)
        self.splash_scale = tk.IntVar(value=40)
        self.zip_var = tk.BooleanVar(value=False)
        self.target_vars = {k: tk.BooleanVar(value=d) for k, _, d in TARGETS}
        self.info_var = tk.StringVar(value="Choose a source image to begin.")
        self.status_var = tk.StringVar(value="")

        self._build_ui()
        for v in (self.icon_bg, self.splash_bg, self.icon_scale, self.splash_scale):
            v.trace_add("write", lambda *a: self.schedule_preview())
        self.after(100, self._poll)

    # ---------------- UI ----------------
    def _build_ui(self):
        left = ttk.Frame(self, padding=10)
        left.pack(side="left", fill="y")
        right = ttk.Frame(self, padding=10)
        right.pack(side="left", fill="both", expand=True)

        # source
        f = ttk.LabelFrame(left, text="1. Source image", padding=8)
        f.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.src_var, width=34, state="readonly").pack(side="left")
        ttk.Button(row, text="Browse…", command=self.browse_src).pack(side="left", padx=4)
        ttk.Label(f, textvariable=self.info_var, foreground="gray", wraplength=330).pack(
            anchor="w", pady=(4, 0)
        )

        # style
        f = ttk.LabelFrame(left, text="2. Style", padding=8)
        f.pack(fill="x", pady=(0, 8))
        self._color_row(f, "Icon background", self.icon_bg, 0)
        self._scale_row(f, "Logo size in icon (%)", self.icon_scale, 40, 100, 1)
        self._color_row(f, "Splash background", self.splash_bg, 2)
        self._scale_row(f, "Logo size in splash (%)", self.splash_scale, 10, 80, 3)
        ttk.Label(
            f,
            text="Tip: full-bleed icon art → 100%.  Transparent logo → 70–85%.",
            foreground="gray",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))

        # targets
        f = ttk.LabelFrame(left, text="3. What to generate", padding=8)
        f.pack(fill="x", pady=(0, 8))
        for key, label, _ in TARGETS:
            ttk.Checkbutton(f, text=label, variable=self.target_vars[key]).pack(anchor="w")

        # output
        f = ttk.LabelFrame(left, text="4. Output", padding=8)
        f.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(f)
        row.pack(fill="x")
        ttk.Entry(row, textvariable=self.out_var, width=34).pack(side="left")
        ttk.Button(row, text="Browse…", command=self.browse_out).pack(side="left", padx=4)
        ttk.Checkbutton(f, text="Also create a .zip of everything", variable=self.zip_var).pack(
            anchor="w", pady=(4, 0)
        )

        self.gen_btn = ttk.Button(left, text="Generate assets", command=self.generate)
        self.gen_btn.pack(fill="x", pady=(4, 4), ipady=4)
        self.progress = ttk.Progressbar(left, mode="determinate")
        self.progress.pack(fill="x")
        ttk.Label(left, textvariable=self.status_var, wraplength=340).pack(anchor="w", pady=4)
        ttk.Button(left, text="Open output folder", command=self.open_folder).pack(fill="x")

        # preview
        ttk.Label(right, text="Live preview", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        grid = ttk.Frame(right)
        grid.pack(fill="both", expand=True, pady=8)
        self.pv_labels = {}
        titles = [
            ("ios", "iOS icon"),
            ("round", "Android round"),
            ("adaptive", "Android adaptive"),
            ("splash", "Splash screen"),
        ]
        for i, (key, title) in enumerate(titles):
            cell = ttk.Frame(grid, padding=8)
            cell.grid(row=0, column=i, sticky="n")
            lbl = tk.Label(cell, bg="#ebebeb", width=22, height=10 if key != "splash" else 22)
            lbl.pack()
            ttk.Label(cell, text=title).pack(pady=(4, 0))
            self.pv_labels[key] = lbl
        ttk.Label(
            right,
            text=(
                "Previews are approximations — iOS and Android apply their own masks on device.\n"
                "Adaptive icons keep the logo inside the central safe zone so it never gets cropped."
            ),
            foreground="gray",
        ).pack(anchor="w")

    def _color_row(self, parent, label, var, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        e = ttk.Entry(parent, textvariable=var, width=9)
        e.grid(row=row, column=1, padx=4)
        sw = tk.Button(parent, width=3, relief="solid", bd=1, command=lambda: self.pick_color(var))
        sw.grid(row=row, column=2, padx=2)
        ttk.Button(parent, text="Auto", width=5, command=lambda: self.auto_color(var)).grid(
            row=row, column=3, padx=2
        )

        def refresh(*_):
            try:
                sw.configure(bg=rgb_to_hex(hex_to_rgb(var.get())))
            except ValueError:
                pass

        var.trace_add("write", refresh)
        refresh()

    def _scale_row(self, parent, label, var, lo, hi, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Scale(
            parent, from_=lo, to=hi, orient="horizontal",
            command=lambda v, var=var: var.set(int(float(v))),
        ).grid(row=row, column=1, columnspan=2, sticky="ew", padx=4)
        s = parent.grid_slaves(row=row, column=1)[0]
        s.set(var.get())
        ttk.Label(parent, textvariable=var, width=4).grid(row=row, column=3)

    # ---------------- actions ----------------
    def browse_src(self):
        path = filedialog.askopenfilename(
            title="Select icon / logo image",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp *.bmp *.gif"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            img = Image.open(path).convert("RGBA")
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Cannot open image", str(e))
            return
        self.src = img
        self.src_var.set(path)
        w, h = img.size
        notes = [f"{w}×{h}px"]
        if w != h:
            notes.append("not square — it will be centred and fitted")
        if min(w, h) < 1024:
            notes.append("below 1024px — larger sizes may look soft")
        self.info_var.set("  •  ".join(notes))
        self.auto_color(self.icon_bg)
        self.auto_color(self.splash_bg)
        self.schedule_preview()

    def browse_out(self):
        d = filedialog.askdirectory(title="Output folder")
        if d:
            self.out_var.set(d)

    def pick_color(self, var):
        try:
            initial = rgb_to_hex(hex_to_rgb(var.get()))
        except ValueError:
            initial = "#FFFFFF"
        _, hexv = colorchooser.askcolor(color=initial, parent=self)
        if hexv:
            var.set(hexv.upper())

    def auto_color(self, var):
        """Use the source image's top-left pixel if opaque, else white."""
        if self.src is None:
            return
        r, g, b, a = self.src.getpixel((0, 0))
        var.set(rgb_to_hex((r, g, b)) if a > 200 else "#FFFFFF")

    def open_folder(self):
        p = self.out_var.get()
        if not os.path.isdir(p):
            messagebox.showinfo("Not found", "Output folder does not exist yet.")
            return
        if sys.platform.startswith("win"):
            os.startfile(p)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])

    # ---------------- preview ----------------
    def schedule_preview(self):
        if self._pv_job:
            self.after_cancel(self._pv_job)
        self._pv_job = self.after(150, self.update_preview)

    def _masters(self):
        return Masters(
            self.src,
            hex_to_rgb(self.icon_bg.get()),
            self.icon_scale.get() / 100,
            hex_to_rgb(self.splash_bg.get()),
            self.splash_scale.get() / 100,
        )

    def update_preview(self):
        self._pv_job = None
        if self.src is None:
            return
        try:
            m = self._masters()
        except ValueError:
            return
        n = self.PREVIEW
        card = Image.new("RGBA", (n + 20, n + 20), (235, 235, 235, 255))

        def on_card(img, size):
            c = card.copy()
            c.alpha_composite(img.convert("RGBA"), ((c.width - size) // 2, (c.height - size) // 2))
            return c

        ios = apply_mask(m.icon.resize((n, n), RES), rounded_mask(n, IOS_RADIUS))
        rnd = apply_mask(m.icon.resize((n, n), RES), circle_mask(n))
        ad_bg = Image.new("RGBA", (1024, 1024), tuple(m.icon_bg) + (255,))
        ad_bg.alpha_composite(m.fg)
        adaptive = apply_mask(ad_bg.resize((n, n), RES), rounded_mask(n, 0.32))
        sp = m.splash(1284, 2778).resize((int(n * 1.0), int(n * 1.0 * 2778 / 1284)), RES)

        self._photos = []
        for key, img in (
            ("ios", on_card(ios, n)),
            ("round", on_card(rnd, n)),
            ("adaptive", on_card(adaptive, n)),
            ("splash", sp.convert("RGBA")),
        ):
            ph = ImageTk.PhotoImage(img)
            self._photos.append(ph)
            self.pv_labels[key].configure(image=ph, width=ph.width(), height=ph.height())

    # ---------------- generate ----------------
    def generate(self):
        if self.busy:
            return
        if self.src is None:
            messagebox.showwarning("No image", "Please choose a source image first.")
            return
        opts = {k: v.get() for k, v in self.target_vars.items()}
        if not any(opts.values()):
            messagebox.showwarning("Nothing selected", "Tick at least one output type.")
            return
        out = self.out_var.get().strip()
        if not out:
            messagebox.showwarning("Output folder", "Please choose an output folder.")
            return
        try:
            m = self._masters()
        except ValueError as e:
            messagebox.showerror("Colour error", str(e))
            return
        jobs = build_jobs(m, opts)
        self.busy = True
        self.gen_btn.configure(state="disabled")
        self.progress.configure(maximum=len(jobs), value=0)
        self.status_var.set(f"Generating {len(jobs)} files…")
        threading.Thread(
            target=self._run, args=(jobs, out, self.zip_var.get()), daemon=True
        ).start()

    def _run(self, jobs, out, make_zip):
        try:
            written = []
            for i, (rel, fn) in enumerate(jobs, 1):
                path = os.path.join(out, *rel.split("/"))
                os.makedirs(os.path.dirname(path), exist_ok=True)
                save_item(path, fn())
                written.append((path, rel))
                self.q.put(("progress", i))
            zpath = None
            if make_zip:
                zpath = os.path.join(out, "app_assets.zip")
                with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
                    for path, rel in written:
                        z.write(path, rel)
            self.q.put(("done", len(written), zpath))
        except Exception as e:  # noqa: BLE001
            self.q.put(("error", str(e)))

    def _poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "progress":
                    self.progress.configure(value=msg[1])
                elif msg[0] == "done":
                    self.busy = False
                    self.gen_btn.configure(state="normal")
                    extra = f"  (zip: {msg[2]})" if msg[2] else ""
                    self.status_var.set(f"Done — {msg[1]} files created.{extra}")
                elif msg[0] == "error":
                    self.busy = False
                    self.gen_btn.configure(state="normal")
                    self.status_var.set("Failed.")
                    messagebox.showerror("Error", msg[1])
        except queue.Empty:
            pass
        self.after(100, self._poll)


def main():
    if sys.platform.startswith("win"):
        try:  # crisp text on high-DPI Windows screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    App().mainloop()


if __name__ == "__main__":
    main()