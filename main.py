"""
INDIA GROUNDWATER BASIN-WISE TWSA DASHBOARD
=============================================
Uses ONLY the Copernicus C3S TWSA (Terrestrial Water Storage Anomaly)
NetCDF dataset, analysed BASIN-WISE using the CWC / India-WRIS river
basin boundaries supplied as a KML file.

For every basin you click (or pick from the dropdown) the app:
  1. Finds every C3S grid point that falls inside that basin polygon.
  2. Averages the TWSA value of those points for every month (2002-2025)
     -> a basin-averaged TWSA time series.
  3. Plots it on a combined, multi-basin comparison graph.
  4. Adds a row to a summary table (latest value, min, max, linear trend).

Multiple basins can be plotted together on the same graph for
comparison; each one gets its own colour (matched between the map
boundary and the graph line) and a checkbox to toggle it on/off.

Dependencies: PyQt5, geopandas, shapely, xarray, matplotlib, pandas, numpy
    pip install PyQt5 geopandas shapely xarray matplotlib pandas numpy netCDF4
"""

import sys
import os
import urllib.parse
import webbrowser
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import xarray as xr
import geopandas as gpd
from shapely.geometry import Point, Polygon, MultiPolygon

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QTableWidget, QTableWidgetItem, QSplitter,
    QMessageBox, QPushButton, QFileDialog, QProgressBar, QComboBox,
    QGroupBox, QGridLayout, QFrame, QDialog, QTextBrowser,
    QTextEdit, QDialogButtonBox, QScrollArea, QLineEdit,
    QListWidget, QListWidgetItem,
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QColor, QBrush

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.backends.backend_qt5agg import (
    FigureCanvasQTAgg as FigureCanvas,
    NavigationToolbar2QT
)
from matplotlib.figure import Figure
from matplotlib.widgets import RectangleSelector
import matplotlib.colors as mcolors


# ===================================================================
#  PATHS  -- EDIT THESE TO MATCH YOUR MACHINE
# ===================================================================

C3S_NC = (r"C:\Users\Sahithi\Desktop\India_Groundwater_Project\data"
          r"\C3S_TWSA_GLOBAL_MONTHLY_200204_202509_v1.0.nc")

BASIN_KML = r"C:\Users\Sahithi\Desktop\India_Groundwater_Project\data\65455357-007b-452d-bad5-f2e331076e1f.kml"


# ===================================================================
#  HELPERS
# ===================================================================

def clean(v):
    if v is None:
        return "Data Unavailable"
    if isinstance(v, float) and np.isnan(v):
        return "Data Unavailable"
    s = str(v).strip()
    if s.lower() in ["nan", "none", "null", ""]:
        return "Data Unavailable"
    return s


def fmt_num(v, decimals=2):
    try:
        if v is None:
            return "N/A"
        f = float(v)
        if np.isnan(f):
            return "N/A"
        return f"{f:.{decimals}f}"
    except (TypeError, ValueError):
        return "N/A"


# ===================================================================
#  KML BASIN PARSER
# ===================================================================

KML_NS = {"kml": "http://www.opengis.net/kml/2.2"}


def _parse_kml_coord_string(text):
    pts = []
    for token in text.split():
        parts = token.strip().split(",")
        if len(parts) >= 2:
            try:
                lon, lat = float(parts[0]), float(parts[1])
                pts.append((lon, lat))
            except ValueError:
                continue
    return pts


def load_basins_from_kml(path):
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"Basin KML not found:\n{path}\n\n"
            f"Update BASIN_KML at the top of this script to the correct "
            f"location of your basin KML file."
        )

    tree = ET.parse(path)
    root = tree.getroot()
    placemarks = root.findall(".//kml:Placemark", KML_NS)

    records = []
    for pm in placemarks:
        attrs = {}
        for sd in pm.findall(".//kml:SimpleData", KML_NS):
            attrs[sd.get("name")] = sd.text

        polygons = []
        for poly_el in pm.findall(".//kml:Polygon", KML_NS):
            outer = poly_el.find(
                "./kml:outerBoundaryIs/kml:LinearRing/kml:coordinates",
                KML_NS)
            if outer is None or not outer.text:
                continue
            ring = _parse_kml_coord_string(outer.text)
            if len(ring) < 4:
                continue

            holes = []
            for inner in poly_el.findall(
                    "./kml:innerBoundaryIs/kml:LinearRing/kml:coordinates",
                    KML_NS):
                if inner.text:
                    hole = _parse_kml_coord_string(inner.text)
                    if len(hole) >= 4:
                        holes.append(hole)
            try:
                poly = Polygon(ring, holes) if holes else Polygon(ring)
                if not poly.is_empty:
                    polygons.append(poly)
            except Exception:
                continue

        if not polygons:
            continue

        geom = MultiPolygon(polygons) if len(polygons) > 1 else polygons[0]
        try:
            geom = geom.buffer(0)
        except Exception:
            pass

        ba_name = (attrs.get("ba_name") or "").strip()
        bacode = (attrs.get("bacode") or "").strip()
        if not ba_name:
            ba_name = f"Basin {bacode}" if bacode else "Unnamed Basin"

        records.append({
            "ba_name": ba_name,
            "bacode": bacode,
            "state": attrs.get("state"),
            "area_sqkm": attrs.get("area_sqkm"),
            "geometry": geom,
        })

    if not records:
        raise ValueError(f"No usable basin polygons were found in:\n{path}")

    gdf = gpd.GeoDataFrame(records, geometry="geometry", crs="EPSG:4326")
    return gdf


def build_basin_colors(names):
    palettes = []
    for cmap_name in ("tab20", "tab20b", "tab20c"):
        try:
            cmap = matplotlib.colormaps[cmap_name]
        except Exception:
            cmap = matplotlib.cm.get_cmap(cmap_name)
        palettes.extend([cmap(i) for i in range(cmap.N)])

    colors = {}
    for i, name in enumerate(sorted(names)):
        colors[name] = mcolors.to_hex(palettes[i % len(palettes)])
    return colors


# ===================================================================
#  BACKGROUND WORKER
# ===================================================================

class BasinSeriesWorker(QThread):
    progress = pyqtSignal(int)
    finished = pyqtSignal(str, object, list)
    error = pyqtSignal(str, str)

    def __init__(self, ds, name, lats, lons):
        super().__init__()
        self.ds = ds
        self.name = name
        self.lats = lats
        self.lons = lons

    def run(self):
        try:
            time_values = self.ds.time.values
            n = len(time_values)

            lats_da = xr.DataArray(self.lats, dims="pts")
            lons_da = xr.DataArray(self.lons, dims="pts")
            subset = self.ds["twsa"].sel(
                lat=lats_da, lon=lons_da, method="nearest")

            mean_series = []
            for i in range(n):
                vals = subset.isel(time=i).values
                vals = vals[~np.isnan(vals)]
                mean_series.append(
                    float(np.mean(vals)) if len(vals) else np.nan)
                if i % 10 == 0 or i == n - 1:
                    self.progress.emit(int((i + 1) / n * 100))

            self.finished.emit(self.name, time_values, mean_series)
        except Exception as e:
            self.error.emit(self.name, str(e))


# ===================================================================
#  MULTI-BASIN COMPARISON GRAPH
# ===================================================================

class BasinGraphCanvas(FigureCanvas):

    def __init__(self):
        self.fig = Figure(figsize=(8, 6))
        self.fig.subplots_adjust(top=0.90, bottom=0.14, left=0.10, right=0.97)
        self.ax = self.fig.add_subplot(111)
        super().__init__(self.fig)

        self._series = {}

        self.annotation = self.ax.annotate(
            "", xy=(0, 0), xytext=(15, 15), textcoords="offset points",
            bbox=dict(boxstyle="round", fc="white", alpha=0.9),
            arrowprops=dict(arrowstyle="->"))
        self.annotation.set_visible(False)
        self.mpl_connect("motion_notify_event", self._hover)

        self._init_placeholder()

    def _init_placeholder(self):
        self.ax.clear()
        self.ax.text(
            0.5, 0.5,
            "Click a basin on the map (or pick one from the dropdown)\n"
            "to see its TWSA time series here.",
            ha="center", va="center", transform=self.ax.transAxes,
            color="gray", fontsize=11)
        self.ax.set_title("Basin-wise TWSA Time Series (Copernicus C3S)",
                           fontsize=12, fontweight="bold", color="#1f3c88")
        self.draw_idle()

    def _hover(self, event):
        if event.inaxes != self.ax or not self.ax.lines:
            self.annotation.set_visible(False)
            self.draw_idle()
            return
        for line in self.ax.lines:
            cont, ind = line.contains(event)
            if cont:
                x = line.get_xdata()[ind["ind"][0]]
                y = line.get_ydata()[ind["ind"][0]]
                self.annotation.xy = (x, y)
                self.annotation.set_text(f"{line.get_label()}\n{y:.2f} cm")
                self.annotation.set_visible(True)
                self.draw_idle()
                return
        self.annotation.set_visible(False)
        self.draw_idle()

    def add_or_update(self, name, dates, values, color):
        visible = self._series.get(name, {}).get("visible", True)
        self._series[name] = {
            "dates": dates, "values": values,
            "color": color, "visible": visible,
        }

    def set_visible(self, name, visible):
        if name in self._series:
            self._series[name]["visible"] = visible

    def remove(self, name):
        self._series.pop(name, None)

    def clear_all(self):
        self._series.clear()

    def names(self):
        return list(self._series.keys())

    def has_any_data(self):
        return len(self._series) > 0

    def redraw(self):
        self.ax.clear()
        self.annotation = self.ax.annotate(
            "", xy=(0, 0), xytext=(15, 15), textcoords="offset points",
            bbox=dict(boxstyle="round", fc="white", alpha=0.9),
            arrowprops=dict(arrowstyle="->"))
        self.annotation.set_visible(False)

        any_plotted = False
        for name, s in self._series.items():
            if not s["visible"]:
                continue
            dates, values = s["dates"], s["values"]
            if dates is None or len(dates) == 0:
                continue
            self.ax.plot(
                dates, values, linewidth=2, color=s["color"],
                marker="o", markersize=3, label=name)
            any_plotted = True

        if not any_plotted:
            if self.has_any_data():
                self.ax.text(
                    0.5, 0.5,
                    "No basin selected.\nTick a checkbox in the legend "
                    "panel to display it.",
                    ha="center", va="center", transform=self.ax.transAxes,
                    color="gray", fontsize=10)
            else:
                self.ax.text(
                    0.5, 0.5,
                    "Click a basin on the map (or pick one from the "
                    "dropdown)\nto see its TWSA time series here.",
                    ha="center", va="center", transform=self.ax.transAxes,
                    color="gray", fontsize=11)

        self.ax.set_title("Basin-wise TWSA Time Series (Copernicus C3S, "
                           "2002\u20132025)",
                           fontsize=12, fontweight="bold", color="#1f3c88")
        self.ax.set_xlabel("Year", fontsize=10)
        self.ax.set_ylabel("Water Storage Anomaly  (cm, TWSA)", fontsize=10)
        self.ax.grid(True, color="gray", linestyle="--",
                      linewidth=0.5, alpha=0.5)
        self.ax.tick_params(labelsize=9)

        if any_plotted:
            self.ax.legend(loc="upper right", fontsize=8, framealpha=0.9,
                            facecolor="white", edgecolor="#d0d7e2", ncol=1)

        self.draw_idle()


# ===================================================================
#  BASIN LEGEND / VISIBILITY PANEL
# ===================================================================

class BasinLegendPanel(QGroupBox):

    visibility_changed = pyqtSignal(str, bool)
    clear_all_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__("\U0001F4CA  Basins on Graph (tick to show/hide)",
                          parent)
        self.setStyleSheet("""
            QGroupBox { font-size:13px; font-weight:bold; color:#1f3c88;
                        border:2px solid #1f3c88; border-radius:8px;
                        margin-top:6px; padding:6px; }
            QGroupBox::title { subcontrol-origin:margin; left:10px;
                               padding:0 6px; background:white; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)

        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet(
            "QListWidget { border:1px solid #d0d7e2; background:white; }")
        self.list_widget.setFixedHeight(110)
        self.list_widget.itemChanged.connect(self._on_item_changed)

        btn_row = QHBoxLayout()
        self.btn_clear = QPushButton("\U0001F5D1  Clear Graph")
        self.btn_clear.setStyleSheet(
            "QPushButton { background:#64748b; color:white; border:none;"
            " padding:6px; border-radius:5px; font-weight:bold;"
            " font-size:12px; }"
            "QPushButton:hover { background:#475569; }")
        self.btn_clear.clicked.connect(self._on_clear)
        btn_row.addWidget(self.btn_clear)
        btn_row.addStretch()

        layout.addWidget(self.list_widget)
        layout.addLayout(btn_row)

    def ensure_item(self, name, color):
        for i in range(self.list_widget.count()):
            if self.list_widget.item(i).data(Qt.UserRole) == name:
                return
        item = QListWidgetItem(f"\u25CF  {name}")
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(Qt.Checked)
        item.setForeground(QBrush(QColor(color)))
        item.setData(Qt.UserRole, name)
        self.list_widget.blockSignals(True)
        self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)

    def _on_item_changed(self, item):
        name = item.data(Qt.UserRole)
        visible = (item.checkState() == Qt.Checked)
        self.visibility_changed.emit(name, visible)

    def _on_clear(self):
        self.list_widget.clear()
        self.clear_all_requested.emit()


# ===================================================================
#  MAP CANVAS  (MODIFIED - Image 2 style)
# ===================================================================

class MapCanvas(FigureCanvas):

    def __init__(self, main_window):
        self.main_window = main_window
        self.fig = Figure(figsize=(8, 6))
        self.ax = self.fig.add_subplot(111)
        super().__init__(self.fig)

        self.basins = load_basins_from_kml(BASIN_KML)
        self.basins["area_sqkm"] = pd.to_numeric(
            self.basins["area_sqkm"], errors="coerce")

        self.basin_colors = build_basin_colors(
            self.basins["ba_name"].tolist())

        self.ds = xr.open_dataset(C3S_NC)

        latest = self.ds["twsa"].isel(time=-1)
        df = latest.to_dataframe().reset_index().dropna()
        gdf_pts = gpd.GeoDataFrame(
            df, geometry=gpd.points_from_xy(df.lon, df.lat),
            crs="EPSG:4326")

        joined = gpd.sjoin(
            gdf_pts, self.basins[["ba_name", "geometry"]],
            how="inner", predicate="within")
        joined = joined.drop(columns=[c for c in ("index_right",)
                                       if c in joined.columns])
        self.gdf = joined.reset_index(drop=True)

        # Pre-load India + neighbours boundary for fast redraws
        self._india_gdf   = None
        self._neighb_gdf  = None
        self._load_boundaries()

        self.draw_map()

        self.rectangle_selector = RectangleSelector(
            self.ax, self.on_select,
            useblit=True, button=[1],
            minspanx=0.5, minspany=0.5, interactive=True)
        self.fig.canvas.mpl_connect("button_press_event", self.on_click)

    # ------------------------------------------------------------------
    #  Load country / state boundaries from Natural Earth
    # ------------------------------------------------------------------
    def _load_boundaries(self):
        """
        Try to load boundary data from geopandas Natural Earth datasets.
        Falls back gracefully if not available.
        """
        try:
            # Country outlines (low-res built-in)
            world = gpd.read_file(
                gpd.datasets.get_path("naturalearth_lowres"))
            self._india_gdf  = world[world["name"] == "India"].copy()
            # Neighbouring countries clipped to map extent
            neighbours = world[world["name"].isin([
                "Pakistan", "China", "Nepal", "Bhutan",
                "Bangladesh", "Myanmar", "Sri Lanka",
                "Afghanistan",
            ])].copy()
            self._neighb_gdf = neighbours
        except Exception:
            # geopandas >= 1.0 deprecated datasets; try naturalearth_scale
            try:
                import importlib
                ne = importlib.import_module(
                    "geodatasets") if False else None          # placeholder
                # silently skip border drawing if unavailable
                pass
            except Exception:
                pass

    # ------------------------------------------------------------------
    #  draw_map  (Image-2 style)
    # ------------------------------------------------------------------
    def draw_map(self):
        self.ax.clear()

        # ── 1. Light background for the map area ──────────────────────
        self.ax.set_facecolor("#eaf3fb")          # pale ocean blue

        # ── 2. Neighbouring countries (grey fill) ─────────────────────
        if self._neighb_gdf is not None and not self._neighb_gdf.empty:
            self._neighb_gdf.plot(
                ax=self.ax,
                facecolor="#d4d4d4",
                edgecolor="#888888",
                linewidth=0.8,
                zorder=1,
            )

        # ── 3. Basin fills (coloured, semi-transparent) ───────────────
        for _, row in self.basins.iterrows():
            color = self.basin_colors.get(row["ba_name"], "#1f3c88")
            gpd.GeoSeries([row["geometry"]], crs="EPSG:4326").plot(
                ax=self.ax,
                facecolor=color,
                edgecolor="#333333",
                linewidth=1.6,
                alpha=0.22,
                zorder=2,
            )

        # ── 4. TWSA scatter dots ──────────────────────────────────────
        sc = self.gdf.plot(
            ax=self.ax,
            column="twsa",
            cmap="Spectral",
            markersize=20,
            legend=True,
            legend_kwds={
                "shrink": 0.65,
                "label": "TWSA (cm)",
                "pad": 0.02,
            },
            zorder=3,
        )

        # ── 5. India outer border (thin dark grey) ────────────────────
        if self._india_gdf is not None and not self._india_gdf.empty:
            self._india_gdf.boundary.plot(
                ax=self.ax,
                color="#444444",
                linewidth=1.0,
                zorder=6,
            )
        else:
            # Fallback: draw basin union as a proxy for India border
            try:
                from shapely.ops import unary_union
                india_union = unary_union(self.basins.geometry.values)
                gpd.GeoSeries([india_union], crs="EPSG:4326").boundary.plot(
                    ax=self.ax,
                    color="#444444",
                    linewidth=1.0,
                    zorder=6,
                )
            except Exception:
                pass

        # ── 6. Basin boundary lines (on top of dots) ──────────────────
        for _, row in self.basins.iterrows():
            gpd.GeoSeries([row["geometry"]], crs="EPSG:4326").boundary.plot(
                ax=self.ax,
                color="#111111",
                linewidth=1.2,
                zorder=5,
            )

        # ── 7. Basin name labels ───────────────────────────────────────
        for _, row in self.basins.iterrows():
            try:
                rp = row["geometry"].representative_point()
                self.ax.text(
                    rp.x, rp.y, row["ba_name"],
                    fontsize=6, color="#0f172a",
                    fontweight="bold",
                    ha="center", va="center",
                    zorder=8,
                    bbox=dict(
                        boxstyle="round,pad=0.15",
                        facecolor="white",
                        edgecolor="none",
                        alpha=0.55,
                    ),
                )
            except Exception:
                pass

        # ── 8. Major river name labels (italic, like image 2) ─────────
        river_labels = [
            ("Ganga",         83,  26),
            ("Yamuna",        78,  28),
            ("Brahmaputra",   92,  26),
            ("Godavari",      80,  18),
            ("Krishna",       78,  16),
            ("Narmada",       77,  22),
            ("Tapi",          75,  21),
            ("Mahanadi",      84,  20),
            ("Kaveri",        78,  11),
        ]
        for rname, rlon, rlat in river_labels:
            self.ax.text(
                rlon, rlat, rname,
                fontsize=7.5, color="#1a1a1a",
                style="italic", fontweight="bold",
                ha="center", va="center",
                zorder=9,
            )

        # ── 9. Lat / Lon ticks & labels (Image-2 style) ───────────────
        lon_ticks = list(range(68, 99, 2))
        lat_ticks = list(range(6,  39, 2))
        self.ax.set_xticks(lon_ticks)
        self.ax.set_yticks(lat_ticks)
        self.ax.set_xticklabels(
            [str(v) for v in lon_ticks], fontsize=8, color="#222")
        self.ax.set_yticklabels(
            [str(v) for v in lat_ticks], fontsize=8, color="#222")
        self.ax.tick_params(
            left=True, bottom=True,
            labelleft=True, labelbottom=True,
            length=4, width=0.8, color="#555",
        )

        # ── 10. Grid, limits, aspect, title ───────────────────────────
        self.ax.grid(
            True, color="#888888", linestyle="--",
            linewidth=0.4, alpha=0.55, zorder=0,
        )
        self.ax.set_xlim(68, 98)
        self.ax.set_ylim(6,  38)
        self.ax.set_aspect("equal")
        self.ax.set_title(
            "India River Basins — Latest TWSA\n"
            "(click a basin, or drag a rectangle)",
            fontsize=11, fontweight="bold", pad=8,
        )

        self.fig.tight_layout(pad=1.2)
        self.draw_idle()

    # ------------------------------------------------------------------
    #  Interaction helpers (unchanged)
    # ------------------------------------------------------------------
    def basin_for_point(self, lon, lat):
        pt = Point(lon, lat)
        hits = self.basins[self.basins.geometry.contains(pt)]
        if not hits.empty:
            return hits.iloc[0]["ba_name"]
        dists = self.basins.geometry.distance(pt)
        return self.basins.loc[dists.idxmin(), "ba_name"]

    def get_basin_points(self, name):
        sub = self.gdf[self.gdf["ba_name"] == name]
        if not sub.empty:
            return sub["lat"].tolist(), sub["lon"].tolist()

        row = self.basins[self.basins["ba_name"] == name]
        if row.empty:
            return [], []
        centroid = row.geometry.iloc[0].representative_point()
        d2 = ((self.gdf.geometry.x - centroid.x) ** 2 +
              (self.gdf.geometry.y - centroid.y) ** 2)
        if d2.empty:
            return [], []
        nearest = self.gdf.loc[d2.idxmin()]
        return [nearest["lat"]], [nearest["lon"]]

    def get_basin_meta(self, name):
        row = self.basins[self.basins["ba_name"] == name]
        if row.empty:
            return {"code": "-", "state": "-", "area": "-"}
        r = row.iloc[0]
        return {
            "code": clean(r["bacode"]),
            "state": clean(r["state"]),
            "area": clean(r["area_sqkm"]),
        }

    def on_click(self, event):
        if event.xdata is None or event.ydata is None:
            return
        name = self.basin_for_point(event.xdata, event.ydata)
        self.main_window.request_basin(name)

    def on_select(self, eclick, erelease):
        if eclick.xdata is None or erelease.xdata is None:
            return
        x1, x2 = sorted([eclick.xdata, erelease.xdata])
        y1, y2 = sorted([eclick.ydata, erelease.ydata])

        selected = self.gdf[
            (self.gdf.geometry.x >= x1) & (self.gdf.geometry.x <= x2) &
            (self.gdf.geometry.y >= y1) & (self.gdf.geometry.y <= y2)
        ]
        if selected.empty:
            QMessageBox.information(self.main_window, "Selection",
                                     "No TWSA points found in selection.")
            return

        basins_covered = sorted(selected["ba_name"].unique().tolist())
        QMessageBox.information(
            self.main_window, "Rectangle Statistics",
            f"Selected Points : {len(selected)}\n"
            f"Basins Covered  : {', '.join(basins_covered)}\n\n"
            f"Average TWSA    : {selected['twsa'].mean():.2f} cm\n"
            f"Maximum TWSA    : {selected['twsa'].max():.2f} cm\n"
            f"Minimum TWSA    : {selected['twsa'].min():.2f} cm")

        meta = {"code": "-", "state": ", ".join(basins_covered),
                "area": "-"}
        self.main_window.start_series_job(
            "Custom Rectangle Area",
            selected["lat"].tolist(), selected["lon"].tolist(),
            meta, color="#64748b")


# ===================================================================
#  BASIN SELECTION PANEL (dropdown)
# ===================================================================

class BasinSelectionPanel(QGroupBox):

    plot_requested = pyqtSignal(str)
    clear_requested = pyqtSignal()

    def __init__(self, basin_names, parent=None):
        super().__init__("\U0001F4CD  Basin Selection", parent)
        self.setStyleSheet("""
            QGroupBox { font-size:14px; font-weight:bold; color:#1f3c88;
                        border:2px solid #1f3c88; border-radius:8px;
                        margin-top:6px; padding:8px; }
            QGroupBox::title { subcontrol-origin:margin; left:10px;
                               padding:0 6px; background:white; }
        """)

        LBL = "font-weight:bold; color:#0f172a; font-size:14px;"
        CBOX = """QComboBox { border:1px solid #1f3c88; border-radius:5px;
                               padding:5px 8px; font-size:13px;
                               min-width:280px; background:white; }
                  QComboBox::drop-down { border:none; }
                  QComboBox QAbstractItemView {
                      selection-background-color:#2f5bd6; }"""

        def BTN(bg, hv):
            return (f"QPushButton {{ background:{bg}; color:white;"
                    f" border:none; padding:8px; border-radius:6px;"
                    f" font-weight:bold; font-size:13px; }}"
                    f"QPushButton:hover {{ background:{hv}; }}")

        label = QLabel("River Basin :")
        label.setStyleSheet(LBL)

        self.combo_basin = QComboBox()
        self.combo_basin.setStyleSheet(CBOX)
        self.combo_basin.addItem("-- Select River Basin --")
        for n in sorted(basin_names):
            self.combo_basin.addItem(n)

        self.btn_plot = QPushButton("\u25B6  Plot Basin")
        self.btn_plot.setFixedWidth(140)
        self.btn_plot.setStyleSheet(BTN("#1f3c88", "#2f5bd6"))
        self.btn_plot.clicked.connect(self._on_plot)

        self.btn_clear = QPushButton("\u21BA  Clear Graph")
        self.btn_clear.setFixedWidth(140)
        self.btn_clear.setStyleSheet(BTN("#64748b", "#475569"))
        self.btn_clear.clicked.connect(self.clear_requested.emit)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color:#e90c0c; font-size:11px;")
        self.status_lbl.setWordWrap(True)

        layout = QGridLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(10, 10, 10, 6)
        layout.addWidget(label, 0, 0)
        layout.addWidget(self.combo_basin, 0, 1)
        layout.addWidget(self.btn_plot, 0, 2)
        layout.addWidget(self.btn_clear, 0, 3)
        layout.addWidget(self.status_lbl, 1, 0, 1, 4)
        layout.setColumnStretch(4, 1)

    def _on_plot(self):
        name = self.combo_basin.currentText()
        if name.startswith("--"):
            self.status_lbl.setText("\u26A0 Please select a basin first.")
            return
        self.plot_requested.emit(name)
        self.status_lbl.setText(f"\u2714 Plotting basin: {name}")


# ===================================================================
#  INPUT SELECTION PANEL (Lat / Lon / State / District)
# ===================================================================

INDIA_STATE_DATA = {
    "Andhra Pradesh": {
        "lat_range": (12.5, 19.9), "lon_range": (77.0, 84.7),
        "districts": ["Anantapur", "Chittoor", "East Godavari", "Guntur",
                      "Krishna", "Kurnool", "Nellore", "Prakasam",
                      "Srikakulam", "Visakhapatnam", "Vizianagaram",
                      "West Godavari", "YSR Kadapa"],
    },
    "Arunachal Pradesh": {
        "lat_range": (26.6, 29.5), "lon_range": (91.5, 97.4),
        "districts": ["Anjaw", "Changlang", "Dibang Valley", "East Kameng",
                      "East Siang", "Itanagar", "Lohit", "Lower Dibang Valley",
                      "Lower Subansiri", "Papum Pare", "Tawang", "Tirap",
                      "Upper Siang", "Upper Subansiri", "West Kameng", "West Siang"],
    },
    "Assam": {
        "lat_range": (24.1, 27.9), "lon_range": (89.7, 96.0),
        "districts": ["Baksa", "Barpeta", "Biswanath", "Bongaigaon",
                      "Cachar", "Charaideo", "Chirang", "Darrang",
                      "Dhemaji", "Dhubri", "Dibrugarh", "Goalpara",
                      "Golaghat", "Hailakandi", "Hojai", "Jorhat",
                      "Kamrup", "Kamrup Metropolitan", "Karbi Anglong",
                      "Karimganj", "Kokrajhar", "Lakhimpur", "Majuli",
                      "Morigaon", "Nagaon", "Nalbari", "Sivasagar",
                      "Sonitpur", "South Salmara-Mankachar", "Tinsukia",
                      "Udalguri", "West Karbi Anglong"],
    },
    "Bihar": {
        "lat_range": (24.3, 27.5), "lon_range": (83.3, 88.3),
        "districts": ["Araria", "Arwal", "Aurangabad", "Banka", "Begusarai",
                      "Bhagalpur", "Bhojpur", "Buxar", "Darbhanga", "East Champaran",
                      "Gaya", "Gopalganj", "Jamui", "Jehanabad", "Kaimur",
                      "Katihar", "Khagaria", "Kishanganj", "Lakhisarai", "Madhepura",
                      "Madhubani", "Munger", "Muzaffarpur", "Nalanda", "Nawada",
                      "Patna", "Purnia", "Rohtas", "Saharsa", "Samastipur",
                      "Saran", "Sheikhpura", "Sheohar", "Sitamarhi", "Siwan",
                      "Supaul", "Vaishali", "West Champaran"],
    },
    "Chhattisgarh": {
        "lat_range": (17.8, 24.1), "lon_range": (80.2, 84.4),
        "districts": ["Balod", "Baloda Bazar", "Balrampur", "Bastar", "Bemetara",
                      "Bijapur", "Bilaspur", "Dantewada", "Dhamtari", "Durg",
                      "Gariaband", "Janjgir-Champa", "Jashpur", "Kabirdham",
                      "Kanker", "Kondagaon", "Korba", "Koriya", "Mahasamund",
                      "Mungeli", "Narayanpur", "Raigarh", "Raipur", "Rajnandgaon",
                      "Sukma", "Surajpur", "Surguja"],
    },
    "Goa": {
        "lat_range": (14.9, 15.8), "lon_range": (73.7, 74.3),
        "districts": ["North Goa", "South Goa"],
    },
    "Gujarat": {
        "lat_range": (20.1, 24.7), "lon_range": (68.2, 74.5),
        "districts": ["Ahmedabad", "Amreli", "Anand", "Aravalli", "Banaskantha",
                      "Bharuch", "Bhavnagar", "Botad", "Chhota Udaipur", "Dahod",
                      "Dang", "Devbhoomi Dwarka", "Gandhinagar", "Gir Somnath",
                      "Jamnagar", "Junagadh", "Kheda", "Kutch", "Mahisagar",
                      "Mehsana", "Morbi", "Narmada", "Navsari", "Panchmahal",
                      "Patan", "Porbandar", "Rajkot", "Sabarkantha", "Surat",
                      "Surendranagar", "Tapi", "Vadodara", "Valsad"],
    },
    "Haryana": {
        "lat_range": (27.7, 30.9), "lon_range": (74.5, 77.6),
        "districts": ["Ambala", "Bhiwani", "Charkhi Dadri", "Faridabad",
                      "Fatehabad", "Gurugram", "Hisar", "Jhajjar", "Jind",
                      "Kaithal", "Karnal", "Kurukshetra", "Mahendragarh",
                      "Nuh", "Palwal", "Panchkula", "Panipat", "Rewari",
                      "Rohtak", "Sirsa", "Sonipat", "Yamunanagar"],
    },
    "Himachal Pradesh": {
        "lat_range": (30.4, 33.2), "lon_range": (75.6, 79.0),
        "districts": ["Bilaspur", "Chamba", "Hamirpur", "Kangra", "Kinnaur",
                      "Kullu", "Lahaul and Spiti", "Mandi", "Shimla",
                      "Sirmaur", "Solan", "Una"],
    },
    "Jharkhand": {
        "lat_range": (21.9, 25.3), "lon_range": (83.3, 87.9),
        "districts": ["Bokaro", "Chatra", "Deoghar", "Dhanbad", "Dumka",
                      "East Singhbhum", "Garhwa", "Giridih", "Godda",
                      "Gumla", "Hazaribagh", "Jamtara", "Khunti", "Koderma",
                      "Latehar", "Lohardaga", "Pakur", "Palamu", "Ramgarh",
                      "Ranchi", "Sahibganj", "Seraikela Kharsawan", "Simdega",
                      "West Singhbhum"],
    },
    "Karnataka": {
        "lat_range": (11.6, 18.4), "lon_range": (74.1, 78.6),
        "districts": ["Bagalkot", "Bangalore Rural", "Bangalore Urban", "Belagavi",
                      "Bellary", "Bidar", "Chamarajanagar", "Chikkaballapur",
                      "Chikkamagaluru", "Chitradurga", "Dakshina Kannada",
                      "Davanagere", "Dharwad", "Gadag", "Hassan", "Haveri",
                      "Kalaburagi", "Kodagu", "Kolar", "Koppal", "Mandya",
                      "Mysuru", "Raichur", "Ramanagara", "Shivamogga", "Tumkur",
                      "Udupi", "Uttara Kannada", "Vijayapura", "Yadgir"],
    },
    "Kerala": {
        "lat_range": (8.3, 12.8), "lon_range": (74.9, 77.4),
        "districts": ["Alappuzha", "Ernakulam", "Idukki", "Kannur", "Kasaragod",
                      "Kollam", "Kottayam", "Kozhikode", "Malappuram",
                      "Palakkad", "Pathanamthitta", "Thiruvananthapuram",
                      "Thrissur", "Wayanad"],
    },
    "Madhya Pradesh": {
        "lat_range": (21.1, 26.9), "lon_range": (74.0, 82.8),
        "districts": ["Agar Malwa", "Alirajpur", "Anuppur", "Ashoknagar", "Balaghat",
                      "Barwani", "Betul", "Bhind", "Bhopal", "Burhanpur", "Chhatarpur",
                      "Chhindwara", "Damoh", "Datia", "Dewas", "Dhar", "Dindori",
                      "Guna", "Gwalior", "Harda", "Hoshangabad", "Indore", "Jabalpur",
                      "Jhabua", "Katni", "Khandwa", "Khargone", "Mandla", "Mandsaur",
                      "Morena", "Narsinghpur", "Neemuch", "Panna", "Raisen",
                      "Rajgarh", "Ratlam", "Rewa", "Sagar", "Satna", "Sehore",
                      "Seoni", "Shahdol", "Shajapur", "Sheopur", "Shivpuri",
                      "Sidhi", "Singrauli", "Tikamgarh", "Ujjain", "Umaria", "Vidisha"],
    },
    "Maharashtra": {
        "lat_range": (15.6, 22.0), "lon_range": (72.6, 80.9),
        "districts": ["Ahmednagar", "Akola", "Amravati", "Aurangabad", "Beed",
                      "Bhandara", "Buldhana", "Chandrapur", "Dhule", "Gadchiroli",
                      "Gondia", "Hingoli", "Jalgaon", "Jalna", "Kolhapur",
                      "Latur", "Mumbai City", "Mumbai Suburban", "Nagpur",
                      "Nanded", "Nandurbar", "Nashik", "Osmanabad", "Palghar",
                      "Parbhani", "Pune", "Raigad", "Ratnagiri", "Sangli",
                      "Satara", "Sindhudurg", "Solapur", "Thane", "Wardha",
                      "Washim", "Yavatmal"],
    },
    "Manipur": {
        "lat_range": (23.8, 25.7), "lon_range": (93.0, 94.8),
        "districts": ["Bishnupur", "Chandel", "Churachandpur", "Imphal East",
                      "Imphal West", "Jiribam", "Kakching", "Kamjong", "Kangpokpi",
                      "Noney", "Pherzawl", "Senapati", "Tamenglong", "Tengnoupal",
                      "Thoubal", "Ukhrul"],
    },
    "Meghalaya": {
        "lat_range": (25.0, 26.1), "lon_range": (89.8, 92.8),
        "districts": ["East Garo Hills", "East Jaintia Hills", "East Khasi Hills",
                      "North Garo Hills", "Ri Bhoi", "South Garo Hills",
                      "South West Garo Hills", "South West Khasi Hills",
                      "West Garo Hills", "West Jaintia Hills", "West Khasi Hills"],
    },
    "Mizoram": {
        "lat_range": (21.9, 24.5), "lon_range": (92.3, 93.4),
        "districts": ["Aizawl", "Champhai", "Kolasib", "Lawngtlai", "Lunglei",
                      "Mamit", "Saiha", "Saitual", "Serchhip"],
    },
    "Nagaland": {
        "lat_range": (25.2, 27.0), "lon_range": (93.3, 95.3),
        "districts": ["Dimapur", "Kiphire", "Kohima", "Longleng", "Mokokchung",
                      "Mon", "Peren", "Phek", "Tuensang", "Wokha", "Zunheboto"],
    },
    "Odisha": {
        "lat_range": (17.8, 22.6), "lon_range": (81.4, 87.5),
        "districts": ["Angul", "Balangir", "Balasore", "Bargarh", "Bhadrak",
                      "Boudh", "Cuttack", "Deogarh", "Dhenkanal", "Gajapati",
                      "Ganjam", "Jagatsinghpur", "Jajpur", "Jharsuguda",
                      "Kalahandi", "Kandhamal", "Kendrapara", "Kendujhar",
                      "Khordha", "Koraput", "Malkangiri", "Mayurbhanj",
                      "Nabarangpur", "Nayagarh", "Nuapada", "Puri", "Rayagada",
                      "Sambalpur", "Sonepur", "Sundargarh"],
    },
    "Punjab": {
        "lat_range": (29.5, 32.5), "lon_range": (73.9, 76.9),
        "districts": ["Amritsar", "Barnala", "Bathinda", "Faridkot", "Fatehgarh Sahib",
                      "Fazilka", "Ferozepur", "Gurdaspur", "Hoshiarpur", "Jalandhar",
                      "Kapurthala", "Ludhiana", "Mansa", "Moga", "Muktsar",
                      "Nawanshahr", "Pathankot", "Patiala", "Rupnagar",
                      "Sahibzada Ajit Singh Nagar", "Sangrur", "Tarn Taran"],
    },
    "Rajasthan": {
        "lat_range": (23.1, 30.2), "lon_range": (69.5, 78.3),
        "districts": ["Ajmer", "Alwar", "Banswara", "Baran", "Barmer", "Bharatpur",
                      "Bhilwara", "Bikaner", "Bundi", "Chittorgarh", "Churu",
                      "Dausa", "Dholpur", "Dungarpur", "Hanumangarh", "Jaipur",
                      "Jaisalmer", "Jalore", "Jhalawar", "Jhunjhunu", "Jodhpur",
                      "Karauli", "Kota", "Nagaur", "Pali", "Pratapgarh",
                      "Rajsamand", "Sawai Madhopur", "Sikar", "Sirohi",
                      "Sri Ganganagar", "Tonk", "Udaipur"],
    },
    "Sikkim": {
        "lat_range": (27.1, 28.1), "lon_range": (88.0, 88.9),
        "districts": ["East Sikkim", "North Sikkim", "South Sikkim", "West Sikkim"],
    },
    "Tamil Nadu": {
        "lat_range": (8.1, 13.6), "lon_range": (76.2, 80.4),
        "districts": ["Ariyalur", "Chengalpattu", "Chennai", "Coimbatore",
                      "Cuddalore", "Dharmapuri", "Dindigul", "Erode", "Kallakurichi",
                      "Kancheepuram", "Kanyakumari", "Karur", "Krishnagiri",
                      "Madurai", "Mayiladuthurai", "Nagapattinam", "Namakkal",
                      "Nilgiris", "Perambalur", "Pudukkottai", "Ramanathapuram",
                      "Ranipet", "Salem", "Sivaganga", "Tenkasi", "Thanjavur",
                      "Theni", "Thoothukudi", "Tiruchirappalli", "Tirunelveli",
                      "Tirupathur", "Tiruppur", "Tiruvallur", "Tiruvannamalai",
                      "Tiruvarur", "Vellore", "Viluppuram", "Virudhunagar"],
    },
    "Telangana": {
        "lat_range": (15.8, 19.9), "lon_range": (77.2, 81.3),
        "districts": ["Adilabad", "Bhadradri Kothagudem", "Hyderabad", "Jagtial",
                      "Jangaon", "Jayashankar Bhupalpally", "Jogulamba Gadwal",
                      "Kamareddy", "Karimnagar", "Khammam", "Kumuram Bheem",
                      "Mahabubabad", "Mahabubnagar", "Mancherial", "Medak",
                      "Medchal Malkajgiri", "Mulugu", "Nagarkurnool", "Nalgonda",
                      "Narayanpet", "Nirmal", "Nizamabad", "Peddapalli",
                      "Rajanna Sircilla", "Ranga Reddy", "Sangareddy", "Siddipet",
                      "Suryapet", "Vikarabad", "Wanaparthy", "Warangal Rural",
                      "Warangal Urban", "Yadadri Bhuvanagiri"],
    },
    "Tripura": {
        "lat_range": (22.9, 24.5), "lon_range": (91.1, 92.3),
        "districts": ["Dhalai", "Gomati", "Khowai", "North Tripura",
                      "Sepahijala", "South Tripura", "Unakoti", "West Tripura"],
    },
    "Uttar Pradesh": {
        "lat_range": (23.9, 30.4), "lon_range": (77.1, 84.6),
        "districts": ["Agra", "Aligarh", "Ambedkar Nagar", "Amethi", "Amroha",
                      "Auraiya", "Ayodhya", "Azamgarh", "Baghpat", "Bahraich",
                      "Ballia", "Balrampur", "Banda", "Barabanki", "Bareilly",
                      "Basti", "Bhadohi", "Bijnor", "Budaun", "Bulandshahr",
                      "Chandauli", "Chitrakoot", "Deoria", "Etah", "Etawah",
                      "Farrukhabad", "Fatehpur", "Firozabad", "Gautam Buddha Nagar",
                      "Ghaziabad", "Ghazipur", "Gonda", "Gorakhpur", "Hamirpur",
                      "Hapur", "Hardoi", "Hathras", "Jalaun", "Jaunpur",
                      "Jhansi", "Kannauj", "Kanpur Dehat", "Kanpur Nagar",
                      "Kasganj", "Kaushambi", "Kheri", "Kushinagar", "Lalitpur",
                      "Lucknow", "Maharajganj", "Mahoba", "Mainpuri", "Mathura",
                      "Mau", "Meerut", "Mirzapur", "Moradabad", "Muzaffarnagar",
                      "Pilibhit", "Pratapgarh", "Prayagraj", "Rae Bareli",
                      "Rampur", "Saharanpur", "Sambhal", "Sant Kabir Nagar",
                      "Shahjahanpur", "Shamli", "Shravasti", "Siddharthnagar",
                      "Sitapur", "Sonbhadra", "Sultanpur", "Unnao", "Varanasi"],
    },
    "Uttarakhand": {
        "lat_range": (28.7, 31.5), "lon_range": (77.6, 81.1),
        "districts": ["Almora", "Bageshwar", "Chamoli", "Champawat", "Dehradun",
                      "Haridwar", "Nainital", "Pauri Garhwal", "Pithoragarh",
                      "Rudraprayag", "Tehri Garhwal", "Udham Singh Nagar",
                      "Uttarkashi"],
    },
    "West Bengal": {
        "lat_range": (21.5, 27.2), "lon_range": (85.8, 89.9),
        "districts": ["Alipurduar", "Bankura", "Birbhum", "Cooch Behar",
                      "Dakshin Dinajpur", "Darjeeling", "Hooghly", "Howrah",
                      "Jalpaiguri", "Jhargram", "Kalimpong", "Kolkata",
                      "Malda", "Murshidabad", "Nadia", "North 24 Parganas",
                      "Paschim Bardhaman", "Paschim Medinipur", "Purba Bardhaman",
                      "Purba Medinipur", "Purulia", "South 24 Parganas",
                      "Uttar Dinajpur"],
    },
}


class InputSelectionPanel(QGroupBox):

    plot_point_requested = pyqtSignal(float, float, str, str)
    reset_requested = pyqtSignal()

    def __init__(self, gdf_pts, parent=None):
        super().__init__("📍  Input Selection", parent)
        self.setStyleSheet("""
            QGroupBox { font-size:14px; font-weight:bold; color:#1f3c88;
                        border:2px solid #1f3c88; border-radius:8px;
                        margin-top:6px; padding:8px; }
            QGroupBox::title { subcontrol-origin:margin; left:10px;
                               padding:0 6px; background:white; }
        """)

        LBL = "font-weight:bold; color:#0f172a; font-size:13px;"
        CBOX = """QComboBox { border:1px solid #b0bcd8; border-radius:5px;
                               padding:4px 8px; font-size:12px;
                               min-width:160px; background:white; }
                  QComboBox::drop-down { border:none; }
                  QComboBox QAbstractItemView {
                      selection-background-color:#2f5bd6;
                      font-size:12px; }"""

        def BTN(bg, hv):
            return (f"QPushButton {{ background:{bg}; color:white;"
                    f" border:none; padding:7px 18px; border-radius:6px;"
                    f" font-weight:bold; font-size:13px; }}"
                    f"QPushButton:hover {{ background:{hv}; }}")

        all_lats = sorted(gdf_pts["lat"].dropna().unique())
        all_lons = sorted(gdf_pts["lon"].dropna().unique())

        lbl_lat = QLabel("Latitude :")
        lbl_lat.setStyleSheet(LBL)
        self.combo_lat = QComboBox()
        self.combo_lat.setStyleSheet(CBOX)
        self.combo_lat.addItem("-- Select Lat --")
        for v in all_lats:
            self.combo_lat.addItem(f"{v:.4f}")

        lbl_lon = QLabel("Longitude :")
        lbl_lon.setStyleSheet(LBL)
        self.combo_lon = QComboBox()
        self.combo_lon.setStyleSheet(CBOX)
        self.combo_lon.addItem("-- Select Lon --")
        for v in all_lons:
            self.combo_lon.addItem(f"{v:.4f}")

        lbl_state = QLabel("State :")
        lbl_state.setStyleSheet(LBL)
        self.combo_state = QComboBox()
        self.combo_state.setStyleSheet(CBOX)
        self.combo_state.addItem("-- Select State --")
        for s in sorted(INDIA_STATE_DATA.keys()):
            self.combo_state.addItem(s)
        self.combo_state.currentTextChanged.connect(self._on_state_changed)

        lbl_dist = QLabel("District :")
        lbl_dist.setStyleSheet(LBL)
        self.combo_dist = QComboBox()
        self.combo_dist.setStyleSheet(CBOX)
        self.combo_dist.addItem("-- Select District --")
        self.combo_dist.setEnabled(False)

        self.btn_plot = QPushButton("▶  Plot")
        self.btn_plot.setFixedWidth(110)
        self.btn_plot.setStyleSheet(BTN("#1f3c88", "#2f5bd6"))
        self.btn_plot.clicked.connect(self._on_plot)

        self.btn_reset = QPushButton("↺  Reset")
        self.btn_reset.setFixedWidth(110)
        self.btn_reset.setStyleSheet(BTN("#64748b", "#475569"))
        self.btn_reset.clicked.connect(self._on_reset)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color:#e90c0c; font-size:11px;")
        self.status_lbl.setWordWrap(True)

        grid = QGridLayout(self)
        grid.setSpacing(8)
        grid.setContentsMargins(12, 10, 12, 8)

        grid.addWidget(lbl_lat,          0, 0)
        grid.addWidget(self.combo_lat,   0, 1)
        grid.addWidget(lbl_lon,          0, 2)
        grid.addWidget(self.combo_lon,   0, 3)
        grid.addWidget(self.btn_plot,    0, 4)

        grid.addWidget(lbl_state,        1, 0)
        grid.addWidget(self.combo_state, 1, 1)
        grid.addWidget(lbl_dist,         1, 2)
        grid.addWidget(self.combo_dist,  1, 3)
        grid.addWidget(self.btn_reset,   1, 4)

        grid.addWidget(self.status_lbl,  2, 0, 1, 5)
        grid.setColumnStretch(5, 1)

    def _on_state_changed(self, state_name):
        self.combo_dist.clear()
        self.combo_dist.addItem("-- Select District --")
        if state_name in INDIA_STATE_DATA:
            districts = INDIA_STATE_DATA[state_name]["districts"]
            for d in sorted(districts):
                self.combo_dist.addItem(d)
            self.combo_dist.setEnabled(True)

            lr = INDIA_STATE_DATA[state_name]["lat_range"]
            lo = INDIA_STATE_DATA[state_name]["lon_range"]
            centre_lat = round((lr[0] + lr[1]) / 2, 4)
            centre_lon = round((lo[0] + lo[1]) / 2, 4)
            self._set_combo_nearest(self.combo_lat, centre_lat)
            self._set_combo_nearest(self.combo_lon, centre_lon)
        else:
            self.combo_dist.setEnabled(False)

    def _set_combo_nearest(self, combo, target):
        best_idx, best_diff = 1, float("inf")
        for i in range(1, combo.count()):
            try:
                val = float(combo.itemText(i))
                diff = abs(val - target)
                if diff < best_diff:
                    best_diff = diff
                    best_idx = i
            except ValueError:
                continue
        combo.setCurrentIndex(best_idx)

    def _on_plot(self):
        lat_txt = self.combo_lat.currentText()
        lon_txt = self.combo_lon.currentText()
        if lat_txt.startswith("--") or lon_txt.startswith("--"):
            self.status_lbl.setText("⚠  Please select both Latitude and Longitude.")
            return
        try:
            lat = float(lat_txt)
            lon = float(lon_txt)
        except ValueError:
            self.status_lbl.setText("⚠  Invalid lat/lon value.")
            return
        state = self.combo_state.currentText()
        dist  = self.combo_dist.currentText()
        if state.startswith("--"):
            state = ""
        if dist.startswith("--"):
            dist = ""
        self.status_lbl.setText(
            f"✔  Plotting nearest grid point to  ({lat:.4f}, {lon:.4f})"
            + (f"  [{state} / {dist}]" if state else ""))
        self.plot_point_requested.emit(lat, lon, state, dist)

    def _on_reset(self):
        self.combo_lat.setCurrentIndex(0)
        self.combo_lon.setCurrentIndex(0)
        self.combo_state.setCurrentIndex(0)
        self.combo_dist.clear()
        self.combo_dist.addItem("-- Select District --")
        self.combo_dist.setEnabled(False)
        self.status_lbl.setText("")
        self.reset_requested.emit()


# ===================================================================
#  FEEDBACK DIALOG
# ===================================================================

class FeedbackDialog(QDialog):

    TEAM_EMAIL = "sahithi12032006@gmail.com"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Send Feedback")
        self.resize(540, 500)
        self.setStyleSheet("""
            QDialog { background:#f5f7fb; }
            QLabel#section { font-size:13px; font-weight:bold;
                             color:#1f3c88; margin-top:4px; }
            QLineEdit, QTextEdit, QComboBox {
                border:1px solid #c8d0e0; border-radius:5px;
                padding:6px 8px; font-size:13px; background:white; }
            QLineEdit:focus, QTextEdit:focus, QComboBox:focus {
                border:1px solid #1f3c88; }
            QPushButton#submit { background:#1f3c88; color:white; border:none;
                padding:9px 24px; border-radius:6px;
                font-weight:bold; font-size:13px; }
            QPushButton#submit:hover    { background:#2f5bd6; }
            QPushButton#submit:disabled { background:#7a90c0; }
            QPushButton#cancel { background:#e2e8f0; color:#334155;
                border:none; padding:9px 18px;
                border-radius:6px; font-size:13px; }
            QPushButton#cancel:hover { background:#cbd5e1; }
        """)
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(22, 18, 22, 18)

        header = QLabel("\U0001F4EC  Send Us Your Feedback")
        header.setStyleSheet(
            "font-size:16px;font-weight:bold;color:#1f3c88;margin-bottom:4px;")
        layout.addWidget(header)

        sep = QFrame(); sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color:#d0d7e2;"); layout.addWidget(sep)

        for lbl_text, attr, ph in [
            ("Your Name  *", "name_edit", "e.g. Sahithi Kukkadapu"),
            ("Your Email  *", "email_edit", "e.g. user@example.com"),
        ]:
            layout.addWidget(self._lbl(lbl_text))
            w = QLineEdit(); w.setPlaceholderText(ph)
            setattr(self, attr, w); layout.addWidget(w)

        layout.addWidget(self._lbl("Feedback Category"))
        self.category_combo = QComboBox()
        self.category_combo.addItems([
            "General Feedback", "Bug / Error Report", "Feature Request",
            "Data / Map Issue", "Performance Issue",
            "UI / Display Issue", "Other",
        ])
        layout.addWidget(self.category_combo)

        layout.addWidget(self._lbl("Overall Rating"))
        self.rating_combo = QComboBox()
        self.rating_combo.addItems([
            "\u2B50\u2B50\u2B50\u2B50\u2B50  Excellent",
            "\u2B50\u2B50\u2B50\u2B50    Good",
            "\u2B50\u2B50\u2B50      Average",
            "\u2B50\u2B50        Needs Improvement",
            "\u2B50          Poor",
        ])
        layout.addWidget(self.rating_combo)

        layout.addWidget(self._lbl("Your Message  *"))
        self.message_edit = QTextEdit()
        self.message_edit.setPlaceholderText(
            "Please describe your feedback in detail\u2026")
        self.message_edit.setFixedHeight(100)
        layout.addWidget(self.message_edit)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color:#e90c0c;font-size:12px;")
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        note = QLabel(
            "\u2139  Clicking 'Send Feedback' will open your default email "
            "client with the form pre-filled.")
        note.setStyleSheet("color:#64748b;font-size:11px;")
        note.setWordWrap(True); layout.addWidget(note)

        btn_row = QHBoxLayout(); btn_row.addStretch()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.submit_btn = QPushButton("\u2709  Send Feedback")
        self.submit_btn.setObjectName("submit")
        self.submit_btn.clicked.connect(self._on_submit)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.submit_btn)
        layout.addLayout(btn_row)

    def _lbl(self, text):
        l = QLabel(text); l.setObjectName("section"); return l

    def _on_submit(self):
        name    = self.name_edit.text().strip()
        email   = self.email_edit.text().strip()
        cat     = self.category_combo.currentText()
        rating  = self.rating_combo.currentText()
        message = self.message_edit.toPlainText().strip()
        if not name:
            self.status_lbl.setText("\u26A0  Please enter your name."); return
        if not email or "@" not in email or "." not in email.split("@")[-1]:
            self.status_lbl.setText("\u26A0  Please enter a valid email."); return
        if not message:
            self.status_lbl.setText("\u26A0  Please write a message."); return
        subject = f"[Basin TWSA Dashboard Feedback] {cat} \u2014 from {name}"
        body = (f"Name     : {name}\nEmail    : {email}\n"
                f"Category : {cat}\nRating   : {rating}\n\n"
                f"--- Message ---\n{message}\n\n"
                f"Sent from: India Groundwater Basin-wise TWSA Dashboard\n"
                f"Institute: CSIR-NGRI, Hyderabad")
        webbrowser.open(
            f"mailto:{self.TEAM_EMAIL}"
            f"?subject={urllib.parse.quote(subject)}"
            f"&body={urllib.parse.quote(body)}")
        self.status_lbl.setStyleSheet("color:green;font-size:12px;")
        self.status_lbl.setText(
            "\u2714  Mail client opened. Please press Send there.")
        self.submit_btn.setEnabled(False)
        self.submit_btn.setText("Opened \u2714")


# ===================================================================
#  MAIN WINDOW
# ===================================================================

class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle(
            "India Groundwater Dashboard \u2014 Basin-wise TWSA Time Series "
            "(Copernicus C3S, 2002\u20132025)")
        self.resize(1700, 950)

        self._worker = None
        self.table_data = []

        self.setStyleSheet("""
        QMainWindow { background:#f5f7fb; }
        QMenuBar { background:#1f3c88; color:white; font-size:14px;
                   font-weight:bold; padding:12px; min-height:55px; }
        QMenuBar::item:selected { background:#2f5bd6; }
        QTableWidget { background:white; border:1px solid #d0d7e2; }
        QHeaderView::section {
            background:#1f3c88; color:white; padding:5px; }
        QPushButton { background:#1f3c88; color:white; border:none;
                      padding:8px; border-radius:6px; font-weight:bold; }
        QPushButton:hover    { background:#2f5bd6; }
        QPushButton:disabled { background:#7a90c0; }
        QLabel#title {
            background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                stop:0 #0f172a, stop:1 #1e3a8a);
            color:white; font-size:20px; font-weight:bold;
            padding:12px; border-radius:10px; }
        QLabel#infobar {
            background:#eef2ff; color:#1f3c88; font-size:12px;
            padding:6px; border-radius:6px; border:1px solid #c7d2fe; }
        QProgressBar { border:1px solid #d0d7e2; border-radius:4px;
                       text-align:center; height:14px; }
        QProgressBar::chunk { background:#2f5bd6; border-radius:4px; }
        """)

        scroll_area = QScrollArea()
        scroll_area.setWidgetResizable(True)
        scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll_area.setStyleSheet("""
            QScrollArea { border:none; background:#f5f7fb; }
            QScrollBar:vertical { background:#e8edf5; width:12px;
                                  border-radius:6px; }
            QScrollBar::handle:vertical { background:darkgray;
                border-radius:6px; min-height:30px; }
            QScrollBar::handle:vertical:hover { background:#2f5bd6; }
            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical { height:0; }
            QScrollBar:horizontal { background:#e8edf5; height:12px;
                                    border-radius:6px; }
            QScrollBar::handle:horizontal { background:#1f3c88;
                border-radius:6px; min-width:30px; }
            QScrollBar::handle:horizontal:hover { background:#2f5bd6; }
            QScrollBar::add-line:horizontal,
            QScrollBar::sub-line:horizontal { width:0; }
        """)

        central = QWidget()
        central.setMinimumSize(1200, 1400)
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(12, 8, 12, 12)

        title = QLabel(
            " INDIA GROUNDWATER DASHBOARD \u2014 BASIN-WISE TWSA "
            "TIME SERIES (Copernicus C3S, 2002\u20132025)")
        title.setObjectName("title")
        title.setAlignment(Qt.AlignCenter)
        main_layout.addWidget(title)

        self.info_bar = QLabel(
            "\u2139  Click any basin on the map, or pick one from the "
            "dropdown below, to plot its basin-averaged TWSA time series.")
        self.info_bar.setObjectName("infobar")
        main_layout.addWidget(self.info_bar)

        # ---- Menu ----
        menu = self.menuBar()
        about    = menu.addMenu(" About")
        help_menu = menu.addMenu(" Help")
        ref_menu  = menu.addMenu(" References")

        about.addAction("Project Info", self.info)
        about.addAction("Tech Stack",   self.tech)
        help_menu.addAction("Workflow", self.flow)
        help_menu.addAction("Contact",  self.contact)
        help_menu.addAction("Credits",  self.credits)
        help_menu.addSeparator()
        help_menu.addAction("\U0001F4EC  Send Feedback", self.open_feedback)
        ref_menu.addAction("Dataset  -  C3S TWSA (.nc)",         self.ref_c3s)
        ref_menu.addAction("Basin Boundaries  -  CWC / India-WRIS (.kml)",
                            self.ref_basins)
        ref_menu.addSeparator()
        ref_menu.addAction("All References", self.ref_all)

        # ---- Map ----
        self.map = MapCanvas(self)

        # ---- Panels ----
        basin_names = self.map.basins["ba_name"].tolist()
        self.input_sel_panel = InputSelectionPanel(self.map.gdf)
        self.input_panel     = BasinSelectionPanel(basin_names)

        main_layout.addWidget(self.input_sel_panel)
        main_layout.addWidget(self.input_panel)

        # ---- Splitters ----
        main_splitter = QSplitter(Qt.Vertical)
        top_splitter  = QSplitter(Qt.Horizontal)

        top_splitter.addWidget(self.map)

        self.graph   = BasinGraphCanvas()
        self.toolbar = NavigationToolbar2QT(self.graph, self)

        graph_widget = QWidget()
        graph_layout = QVBoxLayout(graph_widget)
        graph_layout.addWidget(self.toolbar)

        self.legend_panel = BasinLegendPanel()
        graph_layout.addWidget(self.legend_panel)
        graph_layout.addWidget(self.graph)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        graph_layout.addWidget(self.progress_bar)

        self.save_graph_btn = QPushButton(" Save Graph")
        self.save_graph_btn.setFixedWidth(200)
        self.save_graph_btn.clicked.connect(self.save_graph)
        graph_layout.addWidget(self.save_graph_btn)

        top_splitter.addWidget(graph_widget)
        top_splitter.setSizes([380, 620])

        # ---- Table ----
        self.table = QTableWidget()
        self.table_headers = [
            "Basin Name", "Code", "States Covered", "Area (sq km)",
            "Latest TWSA (cm)", "Min TWSA (cm)", "Max TWSA (cm)",
            "Trend (cm/yr)",
        ]
        self._rebuild_table()

        btn_widget  = QWidget()
        btn_layout  = QHBoxLayout(btn_widget)
        self.save_table_btn  = QPushButton(" Save Table")
        self.reset_table_btn = QPushButton("Reset Table")
        self.save_table_btn.setFixedWidth(180)
        self.reset_table_btn.setFixedWidth(180)
        self.save_table_btn.clicked.connect(self.save_table)
        self.reset_table_btn.clicked.connect(self.reset_table)
        btn_layout.addWidget(self.save_table_btn)
        btn_layout.addWidget(self.reset_table_btn)
        btn_layout.setSpacing(10)
        btn_layout.setAlignment(Qt.AlignLeft)

        table_container = QWidget()
        tc_layout = QVBoxLayout(table_container)
        tc_layout.setContentsMargins(0, 0, 0, 0)
        tc_layout.setSpacing(4)
        table_label = QLabel("\U0001F4CB  Basin Summary Table")
        table_label.setStyleSheet(
            "font-weight:bold; color:#1f3c88; font-size:13px;")
        tc_layout.addWidget(table_label)
        tc_layout.addWidget(self.table)

        main_splitter.addWidget(top_splitter)
        main_splitter.addWidget(table_container)
        main_splitter.setSizes([800, 250])

        main_layout.addWidget(main_splitter)
        main_layout.addWidget(btn_widget)

        scroll_area.setWidget(central)
        self.setCentralWidget(scroll_area)

        # ---- wire signals ----
        self.input_panel.plot_requested.connect(self.request_basin)
        self.input_panel.clear_requested.connect(self.clear_graph)
        self.legend_panel.visibility_changed.connect(self._on_visibility_changed)
        self.legend_panel.clear_all_requested.connect(self.clear_graph)
        self.input_sel_panel.plot_point_requested.connect(self.request_point)
        self.input_sel_panel.reset_requested.connect(self.clear_graph)

    # ---------------- core workflow ----------------

    def request_basin(self, name):
        lats, lons = self.map.get_basin_points(name)
        if not lats:
            QMessageBox.information(
                self, "No Data",
                f"No C3S TWSA grid points were found for basin:\n{name}")
            return
        meta  = self.map.get_basin_meta(name)
        color = self.map.basin_colors.get(name, "#1f3c88")
        self.start_series_job(name, lats, lons, meta, color)

    def request_point(self, lat, lon, state, district):
        gdf = self.map.gdf
        d2  = ((gdf["lat"] - lat) ** 2 + (gdf["lon"] - lon) ** 2)
        if d2.empty:
            QMessageBox.information(self, "No Data",
                                     "No TWSA grid points found near the selected location.")
            return
        nearest   = gdf.loc[d2.idxmin()]
        near_lat  = float(nearest["lat"])
        near_lon  = float(nearest["lon"])
        basin_name = nearest.get("ba_name", "Unknown Basin")

        parts = []
        if state:    parts.append(state)
        if district: parts.append(district)
        label = f"{basin_name}" + (f"  [{', '.join(parts)}]" if parts else "")
        label += f"  ({near_lat:.3f}°N, {near_lon:.3f}°E)"

        meta = {
            "code":  "-",
            "state": state or self.map.get_basin_meta(basin_name).get("state", "-"),
            "area":  self.map.get_basin_meta(basin_name).get("area", "-"),
        }
        self.start_series_job(label, [near_lat], [near_lon], meta, "#e05c00")

    def start_series_job(self, name, lats, lons, meta, color):
        if self._worker is not None and self._worker.isRunning():
            self._worker.quit()
            self._worker.wait()

        self._worker = BasinSeriesWorker(self.map.ds, name, lats, lons)
        self._worker.progress.connect(self.set_progress)
        self._worker.finished.connect(
            lambda n, t, v: self._on_series_finished(n, t, v, meta, color))
        self._worker.error.connect(self._on_series_error)
        self._worker.start()

        self.info_bar.setText(f"\u23F3 Computing basin-averaged TWSA "
                               f"time series for: {name} \u2026")

    def _on_series_finished(self, name, time_values, values, meta, color):
        self.set_progress(100)
        self.graph.add_or_update(name, time_values, values, color)
        self.legend_panel.ensure_item(name, color)
        self.graph.redraw()
        self._update_table_row(name, time_values, values, meta)

        n_points = len(values)
        self.info_bar.setText(
            f"\u2705  {name}  |  Code: {meta.get('code','-')}  |  "
            f"States: {meta.get('state','-')}  |  "
            f"Area: {meta.get('area','-')} sq km  |  "
            f"{n_points} monthly values plotted.")
        self.set_progress(0)

    def _on_series_error(self, name, msg):
        self.set_progress(0)
        QMessageBox.critical(self, "Error",
                              f"Failed to compute time series for "
                              f"'{name}':\n{msg}")

    def _on_visibility_changed(self, name, visible):
        self.graph.set_visible(name, visible)
        self.graph.redraw()

    def clear_graph(self):
        self.graph.clear_all()
        self.graph.redraw()
        self.info_bar.setText(
            "\u2139  Click any basin on the map, or pick one from the "
            "dropdown below, to plot its basin-averaged TWSA time series.")

    # ---------------- progress ----------------

    def set_progress(self, value):
        if value <= 0 or value >= 100:
            self.progress_bar.setVisible(False)
            self.progress_bar.setValue(0)
        else:
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(value)

    # ---------------- table ----------------

    def _update_table_row(self, name, time_values, values, meta):
        vals       = np.array(values, dtype=float)
        valid_mask = ~np.isnan(vals)

        latest = vmin = vmax = trend = None
        if valid_mask.any():
            latest = float(vals[valid_mask][-1])
            vmin   = float(np.nanmin(vals))
            vmax   = float(np.nanmax(vals))

            years = []
            for t in np.array(time_values)[valid_mask]:
                ts = pd.Timestamp(t)
                years.append(ts.year + (ts.dayofyear - 1) / 365.25)
            years = np.array(years)
            if len(years) >= 2:
                slope, _ = np.polyfit(years, vals[valid_mask], 1)
                trend = float(slope)

        record = {
            "name":   name,
            "code":   meta.get("code",  "-"),
            "state":  meta.get("state", "-"),
            "area":   meta.get("area",  "-"),
            "latest": latest, "min": vmin, "max": vmax, "trend": trend,
        }

        for i, rec in enumerate(self.table_data):
            if rec["name"] == name:
                self.table_data[i] = record
                break
        else:
            self.table_data.append(record)

        self._rebuild_table()

    def _rebuild_table(self):
        self.table.clear()
        self.table.setColumnCount(len(self.table_headers))
        self.table.setHorizontalHeaderLabels(self.table_headers)
        self.table.setRowCount(len(self.table_data))

        for row, rec in enumerate(self.table_data):
            values = [
                clean(rec.get("name")),  clean(rec.get("code")),
                clean(rec.get("state")), clean(rec.get("area")),
                fmt_num(rec.get("latest")), fmt_num(rec.get("min")),
                fmt_num(rec.get("max")),    fmt_num(rec.get("trend"), 3),
            ]
            for col, v in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(v))

    def reset_table(self):
        self.table_data = []
        self._rebuild_table()

    def save_table(self):
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Save Table", "", "CSV Files (*.csv)")
        if not file_name:
            return
        rows    = self.table.rowCount()
        cols    = self.table.columnCount()
        headers = [self.table.horizontalHeaderItem(c).text()
                   for c in range(cols)]
        data = [
            [self.table.item(r, c).text() if self.table.item(r, c) else ""
             for c in range(cols)]
            for r in range(rows)
        ]
        pd.DataFrame(data, columns=headers).to_csv(file_name, index=False)
        QMessageBox.information(self, "Saved", f"Table saved to:\n{file_name}")

    def save_graph(self):
        file_name, _ = QFileDialog.getSaveFileName(
            self, "Save Graph", "", "PNG Files (*.png)")
        if file_name:
            self.graph.fig.savefig(file_name, dpi=300)
            QMessageBox.information(self, "Saved",
                                     f"Graph saved to:\n{file_name}")

    # ---------------- menu dialogs ----------------

    def open_feedback(self):
        FeedbackDialog(self).exec_()

    def info(self):
        QMessageBox.information(self, "Project Info", """
 Basin-wise Groundwater TWSA Dashboard (2002\u20132025)
 GIS-based basin-level groundwater monitoring system for India.

 Dataset used:
  \u2022 Copernicus C3S TWSA (Terrestrial Water Storage Anomaly), monthly,
    April 2002 \u2013 September 2025  (the ONLY dataset used)

 Basin boundaries used:
  \u2022 CWC / India-WRIS River Basin Atlas (25 basins, supplied as KML)

 Features:
  \u2022 India river-basin map with TWSA grid overlay
  \u2022 Click any basin -> instant basin-averaged TWSA time series
  \u2022 Basin dropdown for direct selection
  \u2022 Multi-basin comparison on one combined graph
  \u2022 Per-basin checkboxes to show/hide a series
  \u2022 Rectangle tool for custom multi-basin area statistics
  \u2022 Per-basin summary table: latest value, min, max, linear trend
  \u2022 Save graph (PNG) and table (CSV)
  \u2022 Feedback form (Help -> Send Feedback)

 Objective: Study basin-scale groundwater storage variation and
 depletion trends across India using satellite-derived TWSA.
""")

    def tech(self):
        QMessageBox.information(self, "Tech Stack", """
 Python     : https://www.python.org/
 PyQt5      : pip install PyQt5
 GeoPandas  : pip install geopandas
 Shapely    : pip install shapely
 Xarray     : pip install xarray
 Matplotlib : pip install matplotlib
 Pandas     : pip install pandas
 NumPy      : pip install numpy
 netCDF4    : pip install netCDF4   (xarray's NetCDF backend)
""")

    def flow(self):
        QMessageBox.information(self, "Workflow", """
STEP-1: Click any basin polygon on the map
        OR pick a basin from the "Basin Selection" dropdown and
        click "Plot Basin"
STEP-2: Watch the progress bar \u2014 the basin-averaged TWSA time
        series is computed in the background and added to the graph
STEP-3: Tick/untick basins in the legend panel to compare several
        basins on the same graph
STEP-4: Drag a rectangle on the map for custom multi-basin area
        statistics
STEP-5: Check the summary table for latest value / min / max /
        linear trend (cm per year) for every basin you've plotted
STEP-6: Save the graph (PNG) and/or the table (CSV) if needed
""")

    def contact(self):
        QMessageBox.information(self, "Contact", """
 CSIR-NGRI Hyderabad
 research@ngri.res.in
 +91-40-23434600
""")

    def credits(self):
        QMessageBox.information(self, "Credits", """
DEVELOPERS:
Sahithi Kukkadapu
Soma Santhoshi

UNDER GUIDANCE OF:
Dr. Ravi Kumar Muppidi
Dr. Pavan Kumar Vengala

INSTITUTE:
CSIR-NGRI (National Geophysical Research Institute)
Hyderabad
""")

    def _show_ref(self, title, html):
        dlg = QDialog(self); dlg.setWindowTitle(title); dlg.resize(700, 400)
        dlg.setStyleSheet("""
            QDialog { background:#f5f7fb; }
            QTextBrowser { background:white; border:1px solid #d0d7e2;
                border-radius:6px; font-size:13px; padding:10px; }
            QDialogButtonBox QPushButton {
                background:#1f3c88; color:white; border:none;
                padding:7px 20px; border-radius:5px; font-weight:bold; }
            QDialogButtonBox QPushButton:hover { background:#2f5bd6; }
        """)
        layout = QVBoxLayout(dlg)
        h = QLabel(f"<b style='font-size:15px;color:#1f3c88;'>{title}</b>")
        h.setAlignment(Qt.AlignCenter); layout.addWidget(h)
        b = QTextBrowser(); b.setOpenExternalLinks(True)
        b.setHtml(html); layout.addWidget(b)
        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.rejected.connect(dlg.reject); layout.addWidget(btns)
        dlg.exec_()

    def ref_c3s(self):
        self._show_ref("C3S TWSA Dataset", """
        <h3 style="color:#e90c0c;">C3S TWSA \u2014 Copernicus</h3>
        <table cellspacing="8" style="width:100%;">
          <tr><td width="130"><b>File</b></td>
              <td><code>C3S_TWSA_GLOBAL_MONTHLY_200204_202509_v1.0.nc</code></td></tr>
          <tr><td><b>Period</b></td><td>April 2002 \u2013 September 2025 | Monthly</td></tr>
          <tr><td><b>Variable</b></td><td><code>twsa</code> (cm)</td></tr>
          <tr><td><b>Source</b></td><td>ECMWF / Copernicus C3S</td></tr>
          <tr><td><b>URL</b></td>
              <td><a href="https://cds.climate.copernicus.eu/datasets/satellite-terrestrial-water-storage">
              cds.climate.copernicus.eu</a></td></tr>
          <tr><td><b>DOI</b></td>
              <td><a href="https://doi.org/10.24381/cds.7416a773">
              10.24381/cds.7416a773</a></td></tr>
        </table>""")

    def ref_basins(self):
        self._show_ref("India River Basin Boundaries", """
        <h3 style="color:#1f3c88;">CWC / India-WRIS River Basin Atlas</h3>
        <table cellspacing="8" style="width:100%;">
          <tr><td width="150"><b>File</b></td>
              <td>Basin boundaries (.kml), 25 basins, attribute fields
                  <code>ba_name</code>, <code>bacode</code>,
                  <code>state</code>, <code>area_sqkm</code></td></tr>
          <tr><td><b>Prepared by</b></td>
              <td>Central Water Commission (CWC) and Indian Space
                  Research Organisation (ISRO), under the India-WRIS
                  project (2012)</td></tr>
          <tr><td><b>Portal</b></td>
              <td><a href="https://indiawris.gov.in">indiawris.gov.in</a></td></tr>
          <tr><td><b>Projection</b></td><td>WGS84 / EPSG:4326</td></tr>
        </table>""")

    def ref_all(self):
        self._show_ref("All Data References", """
        <h3 style="color:#1f3c88;">All Data References</h3>
        <h4 style="color:#e90c0c;">[1] C3S TWSA</h4>
        <p>Copernicus C3S, 2025. ECMWF.<br>
        <a href="https://doi.org/10.24381/cds.7416a773">
        doi:10.24381/cds.7416a773</a></p>
        <hr style="border:none;border-top:1px solid #e2e8f0;margin:6px 0;">
        <h4 style="color:#1f3c88;">[2] River Basin Atlas of India</h4>
        <p>Central Water Commission (CWC) &amp; Indian Space Research
        Organisation (ISRO), India-WRIS project, 2012.<br>
        <a href="https://indiawris.gov.in">indiawris.gov.in</a></p>
        <p style="color:#94a3b8;font-size:11px;margin-top:12px;">
        Dashboard developed at CSIR-NGRI, Hyderabad under guidance of
        Dr. Ravi Kumar Muppidi &amp; Dr. Pavan Kumar Vengala.</p>""")


# ===================================================================
#  RUN
# ===================================================================

if __name__ == "__main__":
    app = QApplication(sys.argv)
    try:
        window = MainWindow()
    except Exception as e:
        QMessageBox.critical(
            None, "Startup Error",
            f"The dashboard could not start:\n\n{e}\n\n"
            f"Check that C3S_NC and BASIN_KML at the top of this script "
            f"point to the correct files on your machine.")
        sys.exit(1)
    window.showMaximized()
    sys.exit(app.exec_())