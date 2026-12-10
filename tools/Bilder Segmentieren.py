"""SEM-Instanzannotation fuer Cellpose, ohne OpenCV getMouseWheelDelta.

Maus:
  Links ziehen        : aktuelles Partikel malen
  Rechts ziehen       : aktuelles Partikel radieren
  Mausrad             : Pinselradius in Originalpixeln
  Shift + Mausrad     : Zoom an Mausposition
  Mittlere Taste      : Bild verschieben

Tastatur:
  Pfeile              : Cursor um genau 1 Originalpixel verschieben
  P / E / M           : Beim Pfeilbewegung malen / radieren / nur bewegen
  Leertaste           : Einzelpunkt malen oder radieren (im E-Modus radieren)
  Enter               : Naechstes Partikel
  Backspace           : Aktuelles Partikel loeschen
  S                   : Speichern
  Q / Escape          : Speichern und beenden
  Z / X               : Heraus- / hineinzoomen (am Cursor)
  0                   : Gesamtansicht
  C                   : Cursor zentrieren

Speichert Bildname_masks.tif als uint16-Instanzmaske. 0=Hintergrund,
1,2,...=Partikel. Bereits markierte andere Partikel werden beim Malen geschuetzt.
"""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog

import cv2
import numpy as np

# ------------------------- Konfiguration -------------------------
VIEW_W = 1200
VIEW_H = 800
START_BRUSH_RADIUS = 3       # Radius in ORIGINALpixeln; 0 = ein Pixel
MAX_BRUSH_RADIUS = 100
ZOOM_STEP = 1.25
MAX_ZOOM = 32.0             # 32 Bildschirmpixel je Originalpixel
GRID_FROM_ZOOM = 8.0       # Pixelraster ab diesem Zoom
WINDOW = "SEM Annotation - Zoom + Tastatur"


def choose_file():
    root = tk.Tk()
    root.withdraw()
    name = filedialog.askopenfilename(
        title="SEM-Bild auswaehlen",
        filetypes=[("Bilder", "*.png *.jpg *.jpeg *.tif *.tiff *.bmp"),
                   ("Alle Dateien", "*.*")],
    )
    root.destroy()
    return Path(name) if name else None


class Annotator:
    def __init__(self, filename):
        self.path = filename
        raw = cv2.imread(str(filename), cv2.IMREAD_UNCHANGED)
        if raw is None:
            raise RuntimeError(f"Bild kann nicht gelesen werden: {filename}")

        # Nur die Anzeige wird auf 8 Bit reduziert; die Originaldatei bleibt unberuehrt.
        if raw.dtype != np.uint8:
            raw = cv2.normalize(raw, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        if raw.ndim == 2:
            raw = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
        elif raw.shape[2] == 4:
            raw = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
        self.image = raw
        self.h, self.w = raw.shape[:2]

        self.output = filename.with_name(filename.stem + "_masks.tif")
        self.mask = np.zeros((self.h, self.w), dtype=np.uint16)
        if self.output.exists():
            loaded = cv2.imread(str(self.output), cv2.IMREAD_UNCHANGED)
            if loaded is None or loaded.ndim != 2 or loaded.shape != self.mask.shape:
                raise ValueError("Vorhandene Maskendatei hat eine ungueltige Form.")
            if not np.issubdtype(loaded.dtype, np.integer):
                raise ValueError("Maske muss ganzzahlige Partikel-IDs enthalten.")
            self.mask = loaded.astype(np.uint16)
            print(f"Vorhandene Maske geladen: {self.output}")

        self.particle_id = int(self.mask.max()) + 1
        if self.particle_id > 65535:
            raise RuntimeError("Mehr als 65535 Partikel sind mit uint16 nicht moeglich.")
        self.radius = START_BRUSH_RADIUS
        self.mode = "M"      # M=bewegen, P=malen, E=radieren (Pfeiltasten)
        self.cursor_x = self.w // 2
        self.cursor_y = self.h // 2
        self.fit_zoom = min(VIEW_W / self.w, VIEW_H / self.h, 1.0)
        self.zoom = self.fit_zoom
        self.center_x = self.w / 2
        self.center_y = self.h / 2
        self.drag = None     # "paint", "erase" oder "pan"
        self.last_pixel = None
        self.last_mouse = None
        self.dirty = True

        # Reproduzierbare, unterscheidbare Anzeigefarben fuer Masken.
        rng = np.random.default_rng(42)
        self.palette = np.zeros((65536, 3), dtype=np.uint8)
        self.palette[1:] = rng.integers(65, 245, size=(65535, 3), dtype=np.uint8)

    @staticmethod
    def wheel_delta(flags):
        # Das obere 16-Bit-Wort ist eine vorzeichenbehaftete Drehzahl.
        delta = (flags >> 16) & 0xFFFF
        return delta - 0x10000 if delta & 0x8000 else delta

    def screen_to_image(self, x, y):
        px = self.center_x + (x - VIEW_W / 2) / self.zoom
        py = self.center_y + (y - VIEW_H / 2) / self.zoom
        return int(np.floor(px)), int(np.floor(py))

    def image_to_screen(self, x, y):
        return (int(round((x + 0.5 - self.center_x) * self.zoom + VIEW_W / 2)),
                int(round((y + 0.5 - self.center_y) * self.zoom + VIEW_H / 2)))

    def set_cursor(self, x, y):
        self.cursor_x = int(np.clip(x, 0, self.w - 1))
        self.cursor_y = int(np.clip(y, 0, self.h - 1))
        self.dirty = True

    def zoom_at(self, screen_x, screen_y, factor):
        before_x = self.center_x + (screen_x - VIEW_W / 2) / self.zoom
        before_y = self.center_y + (screen_y - VIEW_H / 2) / self.zoom
        new_zoom = float(np.clip(self.zoom * factor, self.fit_zoom, MAX_ZOOM))
        self.zoom = new_zoom
        self.center_x = before_x - (screen_x - VIEW_W / 2) / self.zoom
        self.center_y = before_y - (screen_y - VIEW_H / 2) / self.zoom
        self.dirty = True

    def stamp(self, start, end, erase=False):
        """Zeichnet im Originalbild. Geschuetzte Fremd-IDs bleiben erhalten."""
        x0, y0 = start
        x1, y1 = end
        r = self.radius
        xmin = max(0, min(x0, x1) - r - 1)
        xmax = min(self.w, max(x0, x1) + r + 2)
        ymin = max(0, min(y0, y1) - r - 1)
        ymax = min(self.h, max(y0, y1) + r + 2)
        if xmin >= xmax or ymin >= ymax:
            return

        brush = np.zeros((ymax-ymin, xmax-xmin), dtype=np.uint8)
        a = (x0 - xmin, y0 - ymin)
        b = (x1 - xmin, y1 - ymin)
        if r == 0:
            cv2.line(brush, a, b, 1, 1, lineType=cv2.LINE_8)
        else:
            cv2.line(brush, a, b, 1, 2*r+1, lineType=cv2.LINE_8)
            cv2.circle(brush, b, r, 1, -1)
        roi = self.mask[ymin:ymax, xmin:xmax]
        if erase:
            roi[(brush != 0) & (roi == self.particle_id)] = 0
        else:
            roi[(brush != 0) & (roi == 0)] = self.particle_id
        self.dirty = True

    def on_mouse(self, event, x, y, flags, _param):
        if event == cv2.EVENT_MOUSEWHEEL:
            delta = self.wheel_delta(flags)
            if delta == 0:
                return
            steps = max(1, round(abs(delta) / 120))
            direction = 1 if delta > 0 else -1
            if flags & cv2.EVENT_FLAG_SHIFTKEY:
                self.zoom_at(x, y, ZOOM_STEP ** (direction * steps))
            else:
                self.radius = int(np.clip(self.radius + direction * steps,
                                          0, MAX_BRUSH_RADIUS))
                self.dirty = True
            return

        if event == cv2.EVENT_MBUTTONDOWN:
            self.drag = "pan"
            self.last_mouse = (x, y)
            return
        if event == cv2.EVENT_MBUTTONUP:
            if self.drag == "pan":
                self.drag = None
            return
        if event == cv2.EVENT_MOUSEMOVE and self.drag == "pan":
            if self.last_mouse is not None:
                dx, dy = x-self.last_mouse[0], y-self.last_mouse[1]
                self.center_x -= dx/self.zoom
                self.center_y -= dy/self.zoom
                self.dirty = True
            self.last_mouse = (x, y)
            return

        px, py = self.screen_to_image(x, y)
        inside = 0 <= px < self.w and 0 <= py < self.h
        if event in (cv2.EVENT_LBUTTONDOWN, cv2.EVENT_RBUTTONDOWN):
            if not inside:
                return
            self.set_cursor(px, py)
            self.drag = "paint" if event == cv2.EVENT_LBUTTONDOWN else "erase"
            self.last_pixel = (px, py)
            self.stamp(self.last_pixel, self.last_pixel, erase=self.drag == "erase")
        elif event == cv2.EVENT_MOUSEMOVE:
            if self.drag in ("paint", "erase") and inside:
                self.stamp(self.last_pixel, (px, py), erase=self.drag == "erase")
                self.last_pixel = (px, py)
                self.set_cursor(px, py)
        elif event in (cv2.EVENT_LBUTTONUP, cv2.EVENT_RBUTTONUP):
            self.drag = None
            self.last_pixel = None

    def render(self):
        # source -> display, NEAREST verhindert verwischte Originalpixel.
        matrix = np.array([[self.zoom, 0, VIEW_W/2 - self.center_x*self.zoom],
                           [0, self.zoom, VIEW_H/2 - self.center_y*self.zoom]],
                          dtype=np.float64)
        shown = cv2.warpAffine(self.image, matrix, (VIEW_W, VIEW_H),
                               flags=cv2.INTER_NEAREST,
                               borderMode=cv2.BORDER_CONSTANT,
                               borderValue=(24, 24, 24))
        ids = cv2.warpAffine(self.mask, matrix, (VIEW_W, VIEW_H),
                             flags=cv2.INTER_NEAREST,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=0)
        occupied = ids > 0
        if np.any(occupied):
            shown[occupied] = (0.5 * shown[occupied] +
                               0.5 * self.palette[ids[occupied]]).astype(np.uint8)

        # Rasterlinien an ORIGINALPIXEL-Grenzen (keine Datenveraenderung).
        if self.zoom >= GRID_FROM_ZOOM:
            left = self.center_x - VIEW_W/(2*self.zoom)
            right = self.center_x + VIEW_W/(2*self.zoom)
            top = self.center_y - VIEW_H/(2*self.zoom)
            bottom = self.center_y + VIEW_H/(2*self.zoom)
            for ix in range(max(0, int(np.floor(left))), min(self.w, int(np.ceil(right))+1)):
                sx = int(round((ix-self.center_x)*self.zoom + VIEW_W/2))
                if 0 <= sx < VIEW_W:
                    cv2.line(shown, (sx, 0), (sx, VIEW_H-1), (65, 65, 65), 1)
            for iy in range(max(0, int(np.floor(top))), min(self.h, int(np.ceil(bottom))+1)):
                sy = int(round((iy-self.center_y)*self.zoom + VIEW_H/2))
                if 0 <= sy < VIEW_H:
                    cv2.line(shown, (0, sy), (VIEW_W-1, sy), (65, 65, 65), 1)

        sx, sy = self.image_to_screen(self.cursor_x, self.cursor_y)
        if 0 <= sx < VIEW_W and 0 <= sy < VIEW_H:
            half = max(2, int(round(self.zoom/2)))
            cv2.rectangle(shown, (sx-half, sy-half), (sx+half, sy+half),
                          (0, 255, 255), 1)
            cv2.drawMarker(shown, (sx, sy), (0, 255, 255), cv2.MARKER_CROSS, 8, 1)

        cv2.rectangle(shown, (0, 0), (VIEW_W, 55), (20, 20, 20), -1)
        cv2.putText(shown,
                    f"Partikel {self.particle_id} | Modus {self.mode} | Pinselradius {self.radius} px | Zoom {self.zoom:.2f}x",
                    (10, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.58,
                    (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(shown,
                    "Mausrad: Pinsel | SHIFT+Mausrad: Zoom | Pfeile: 1 Pixel | P/E/M: Modus | ENTER: naechstes | S/Q: speichern",
                    (10, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (215, 215, 215), 1, cv2.LINE_AA)
        return shown

    def save(self):
        if not cv2.imwrite(str(self.output), self.mask):
            raise OSError(f"Maske konnte nicht gespeichert werden: {self.output}")
        n = np.count_nonzero(np.bincount(self.mask.ravel().astype(np.int32))[1:])
        print(f"Gespeichert: {self.output} ({n} Partikel)")

    def keyboard_step(self, dx, dy):
        old = (self.cursor_x, self.cursor_y)
        self.set_cursor(self.cursor_x + dx, self.cursor_y + dy)
        new = (self.cursor_x, self.cursor_y)
        if new != old and self.mode != "M":
            self.stamp(old, new, erase=self.mode == "E")
        # Beim Navigieren ausserhalb des Bildausschnitts Cursor sichtbar halten.
        sx, sy = self.image_to_screen(*new)
        if not (30 <= sx < VIEW_W-30 and 65 <= sy < VIEW_H-30):
            self.center_x, self.center_y = new[0]+0.5, new[1]+0.5
            self.dirty = True

    def run(self):
        cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(WINDOW, self.on_mouse)
        print(__doc__)
        try:
            while True:
                if self.dirty:
                    cv2.imshow(WINDOW, self.render())
                    self.dirty = False
                key = cv2.waitKeyEx(20)
                if key < 0:
                    continue
                # Windows OpenCV: Pfeiltasten sind 24-bit Codes.
                arrows = {
                    2424832: (-1, 0), 2555904: (1, 0),
                    2490368: (0, -1), 2621440: (0, 1),
                }
                if key in arrows:
                    self.keyboard_step(*arrows[key])
                elif key in (13, 10):
                    if np.any(self.mask == self.particle_id):
                        if self.particle_id == 65535:
                            print("Maximale Partikel-ID erreicht.")
                        else:
                            self.particle_id += 1
                            self.mode = "M"
                            self.dirty = True
                elif key in (8, 127):
                    self.mask[self.mask == self.particle_id] = 0
                    self.dirty = True
                elif key in (ord('p'), ord('P')):
                    self.mode = "P"; self.dirty = True
                elif key in (ord('e'), ord('E')):
                    self.mode = "E"; self.dirty = True
                elif key in (ord('m'), ord('M')):
                    self.mode = "M"; self.dirty = True
                elif key == 32:
                    p = (self.cursor_x, self.cursor_y)
                    self.stamp(p, p, erase=self.mode == "E")
                elif key in (ord('s'), ord('S')):
                    self.save()
                elif key in (ord('q'), ord('Q'), 27):
                    self.save()
                    break
                elif key in (ord('x'), ord('X')):
                    self.zoom_at(*self.image_to_screen(self.cursor_x, self.cursor_y), ZOOM_STEP)
                elif key in (ord('z'), ord('Z')):
                    self.zoom_at(*self.image_to_screen(self.cursor_x, self.cursor_y), 1/ZOOM_STEP)
                elif key == ord('0'):
                    self.zoom = self.fit_zoom
                    self.center_x = self.w/2
                    self.center_y = self.h/2
                    self.dirty = True
                elif key in (ord('c'), ord('C')):
                    self.center_x = self.cursor_x + 0.5
                    self.center_y = self.cursor_y + 0.5
                    self.dirty = True
                elif key in (ord('+'), ord('=')):
                    self.radius = min(MAX_BRUSH_RADIUS, self.radius + 1)
                    self.dirty = True
                elif key == ord('-'):
                    self.radius = max(0, self.radius - 1)
                    self.dirty = True
        finally:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    selected = choose_file()
    if selected is not None:
        Annotator(selected).run()
    else:
        print("Kein Bild ausgewaehlt.")
