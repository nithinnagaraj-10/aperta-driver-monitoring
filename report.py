"""
report.py - Professional PDF session report.

    build_report(logger, session_id, incidents_root) -> bytes

Contents: header with session details, overall risk score, key statistics,
written summary, timeline chart with incidents and risk periods, severity
analysis charts, risk-period and incident tables, incident snapshots with
timestamps and severity, practical recommendations and a methodology /
limitations note.

Uses reportlab for layout and matplotlib (headless Agg backend) for charts.
Both are imported lazily so the rest of the app works without them; the API
returns a clear error if they are missing.
"""
from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from risk import LABELS, analyse_session

NAVY = "#0B1120"
INK = "#1B2433"
MUTED = "#5B6678"
LINE = "#DDE2EA"
ACCENT = "#2F5FD0"       # Aperta iris (deep) - brand, never a risk colour
IRIS_LIGHT = "#8DB4FF"
SAFE = "#14A38A"
LEVEL_COLORS = {"low": "#16A34A", "moderate": "#D97706", "high": "#EA580C", "critical": "#DC2626",
                "severe": "#DC2626", "emergency": "#B91C1C"}
TYPE_COLORS = {"PROLONGED_EYE_CLOSURE": "#DC2626", "DROWSINESS_WARNING": "#D97706", "FATIGUE_PREDICTED": "#CA8A04", "LOOKING_AWAY": "#2563EB",
               "PHONE_DETECTED": "#7C3AED", "FACE_NOT_VISIBLE": "#64748B", "CAMERA_UNAVAILABLE": "#94A3B8"}


class ReportUnavailable(RuntimeError):
    pass


def _clock(ts: Optional[float], fmt: str = "%H:%M:%S") -> str:
    return datetime.fromtimestamp(ts).strftime(fmt) if ts else "-"


def _dur(s: Optional[float]) -> str:
    if s is None:
        return "-"
    s = float(s)
    if s < 60:
        return f"{s:.1f} s"
    m, r = divmod(int(round(s)), 60)
    return f"{m} min {r:02d} s" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def _evidence(e: dict) -> str:
    ev = e.get("evidence") or {}
    t = e["event_type"]
    try:
        if t == "PROLONGED_EYE_CLOSURE":
            return f"eyes closed {float(ev.get('closure_s', 0)):.1f} s"
        if t == "FATIGUE_PREDICTED":
            return f"trend {float(ev.get('trend_score', 0)):.0f}/100, rising {float(ev.get('slope_per_min', 0)):.1f}/min"
        if t == "DROWSINESS_WARNING":
            return (f"PERCLOS {100 * float(ev.get('perclos', 0)):.0f}%, {ev.get('long_blinks', 0)} long blinks, "
                    f"{ev.get('yawns', 0)} yawns")
        if t == "LOOKING_AWAY":
            return f"yaw {float(ev.get('abs_yaw_deg', 0)):.0f} deg, pitch {float(ev.get('abs_pitch_deg', 0)):.0f} deg"
        if t == "PHONE_DETECTED":
            return f"confidence {float(ev.get('confidence', 0)):.2f}"
        if t == "FACE_NOT_VISIBLE":
            return f"face missing {float(ev.get('missing_s', 0)):.1f} s"
    except (TypeError, ValueError):
        pass
    return ""


# ------------------------------------------------------------------ charts
def _charts(metrics: List[dict], events: List[dict], analysis: dict):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import dates as mdates
    except ImportError as exc:
        raise ReportUnavailable(f"matplotlib is required for PDF reports: {exc}") from None

    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8, "axes.edgecolor": LINE,
                         "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
                         "axes.spines.top": False, "axes.spines.right": False})
    out = {}

    # --- timeline
    fig, ax = plt.subplots(figsize=(7.2, 2.6), dpi=200)
    if len(metrics) >= 2:
        ts = [datetime.fromtimestamp(m["ts"]) for m in metrics]
        for p in analysis["risk_periods"]:
            ax.axvspan(datetime.fromtimestamp(p["start"]), datetime.fromtimestamp(p["end"]), ymin=0.94, ymax=1,
                       color=LEVEL_COLORS.get(p["level"], "#DC2626"), alpha=0.9, lw=0)
        for e in events:
            a = datetime.fromtimestamp(e["started_at"])
            b = datetime.fromtimestamp(e.get("ended_at") or e["started_at"] + 1)
            ax.axvspan(a, b, color=TYPE_COLORS.get(e["event_type"], "#999"), alpha=0.16, lw=0)
        def series(key, scale=1.0):
            return [None if m.get(key) is None else float(m[key]) * scale for m in metrics]
        ax.plot(ts, series("attention"), color=SAFE, lw=1.6, label="Alertness index")
        ax.plot(ts, series("fatigue_index"), color="#DC2626", lw=1.1, label="Fatigue index")
        if any(m.get("openness") is not None for m in metrics):
            ax.plot(ts, series("openness", 100), color="#2563EB", lw=0.7, alpha=0.7, label="Eye openness %")
        else:
            ax.plot(ts, series("ear", 300), color="#2563EB", lw=0.7, alpha=0.7, label="Eye openness (EAR x300)")
        ax.set_ylim(0, 105)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))
        ax.legend(loc="lower left", bbox_to_anchor=(0, 1.02), ncol=3, frameon=False, fontsize=7)
        ax.grid(axis="y", color=LINE, lw=0.5)
    else:
        ax.text(0.5, 0.5, "Not enough measurements for a timeline", ha="center", va="center", color=MUTED,
                transform=ax.transAxes)
        ax.set_xticks([]); ax.set_yticks([])
    fig.tight_layout()
    out["timeline"] = _png(fig, plt)

    # --- incidents by type (horizontal bars) and by severity (donut)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(7.2, 2.3), dpi=200, gridspec_kw={"width_ratios": [1.6, 1]})
    by_type = analysis["by_type"]
    if by_type:
        names = sorted(by_type, key=lambda k: by_type[k])
        a1.barh([LABELS.get(n, n) for n in names], [by_type[n] for n in names],
                color=[TYPE_COLORS.get(n, "#999") for n in names], height=0.55)
        for i, n in enumerate(names):
            a1.text(by_type[n] + 0.05, i, f"{by_type[n]}  ({analysis['time_by_type'].get(n, 0):.0f} s)",
                    va="center", fontsize=7, color=INK)
        a1.set_xlim(0, max(by_type.values()) * 1.45 + 0.5)
        a1.set_title("Incidents by type", loc="left", fontsize=9, color=INK)
        a1.xaxis.set_visible(False)
        a1.spines["bottom"].set_visible(False)
    else:
        a1.axis("off"); a1.text(0.5, 0.5, "No incidents", ha="center", color=MUTED)
    lv = [(k, v) for k, v in analysis["by_level"].items() if v]
    if lv:
        a2.pie([v for _, v in lv], colors=[LEVEL_COLORS[k] for k, _ in lv], startangle=90,
               wedgeprops={"width": 0.38, "edgecolor": "white"},
               labels=[f"{k} ({v})" for k, v in lv], textprops={"fontsize": 7, "color": INK})
        a2.set_title("Severity", fontsize=9, color=INK)
    else:
        a2.axis("off")
    fig.tight_layout()
    out["breakdown"] = _png(fig, plt)
    return out


FONT_DIR = Path(__file__).resolve().parent / "web" / "fonts"


def _register_fonts() -> tuple:
    """Brand typeface for headings if available, Helvetica otherwise."""
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        if "Barlow-SB" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("Barlow-SB", str(FONT_DIR / "BarlowSemiCondensed-SemiBold.ttf")))
            pdfmetrics.registerFont(TTFont("Barlow-B", str(FONT_DIR / "BarlowSemiCondensed-Bold.ttf")))
        return "Barlow-SB", "Barlow-B"
    except Exception:                                    # missing file / reportlab without TTF support
        return "Helvetica-Bold", "Helvetica-Bold"


def draw_mark(canvas, x: float, y: float, size: float, ink, iris, cut) -> None:
    """The Aperta mark (same geometry as scripts/build_brand.py) as PDF vectors; (x, y) = bottom-left."""
    k = size / 64.0
    P = lambda px, py: (x + px * k, y + (64 - py) * k)
    canvas.saveState()
    canvas.setLineCap(1)
    canvas.setStrokeColor(ink)
    canvas.setLineWidth(4.8 * k)
    for (a, b, c, d) in (((6, 33), (17, 13), (47, 13), (58, 33)), ((15, 45), (21, 49.5), (43, 49.5), (49, 45))):
        canvas.bezier(*P(*a), *P(*b), *P(*c), *P(*d))
    path = canvas.beginPath()
    pts = [(30.6, 22.5), (33.4, 22.5), (41.5, 47.5), (22.5, 47.5)]
    path.moveTo(*P(*pts[0]))
    for pt in pts[1:]:
        path.lineTo(*P(*pt))
    path.close()
    canvas.setFillColor(iris)
    canvas.drawPath(path, stroke=0, fill=1)
    canvas.setStrokeColor(cut)
    canvas.setLineWidth(1.9 * k)
    canvas.line(*P(32, 31), *P(32, 35))
    canvas.line(*P(32, 39), *P(32, 43.5))
    canvas.restoreState()


def _png(fig, plt) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


# ------------------------------------------------------------------ build
def build_report(logger, session_id: int, incidents_root: Path) -> bytes:
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import (Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                        Table, TableStyle)
    except ImportError as exc:
        raise ReportUnavailable(f"reportlab is required for PDF reports (pip install reportlab): {exc}") from None

    summary = logger.session_summary(session_id)
    if summary is None:
        raise KeyError(session_id)
    events = logger.recent_events(session_id, 100000)[::-1]
    metrics = logger.metrics_for(session_id, max_points=1500)
    snaps = logger.snapshots_for(session_id)
    analysis = analyse_session(summary, events, metrics)
    scored = analysis["scored_events"]
    s = summary["session"]
    m = summary["metrics"] or {}
    charts = _charts(metrics, scored, analysis)

    C = colors.HexColor
    head_font, title_font = _register_fonts()
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=13, textColor=C(INK))
    small = ParagraphStyle("small", parent=base, fontSize=7.5, leading=10, textColor=C(MUTED))
    h2 = ParagraphStyle("h2", parent=base, fontName=head_font, fontSize=14, leading=17,
                        spaceBefore=10, spaceAfter=6, textColor=C(NAVY))
    lead = ParagraphStyle("lead", parent=base, fontSize=10, leading=15)
    bullet = ParagraphStyle("bullet", parent=base, leftIndent=12, bulletIndent=2, spaceAfter=4)

    W, H = A4
    margin = 16 * mm
    content_w = W - 2 * margin
    generated = datetime.now().strftime("%d %b %Y, %H:%M")

    def header_footer(canvas, doc):
        canvas.saveState()
        if doc.page == 1:
            canvas.setFillColor(C(NAVY))
            canvas.rect(0, H - 46 * mm, W, 46 * mm, stroke=0, fill=1)
            canvas.setFillColor(C(ACCENT))
            canvas.rect(0, H - 46 * mm, W, 1.4 * mm, stroke=0, fill=1)
            draw_mark(canvas, margin, H - 17.5 * mm, 9 * mm, C("#EDF2F9"), C(IRIS_LIGHT), C(NAVY))
            canvas.setFillColor(colors.white)
            canvas.setFont(title_font, 15)
            canvas.drawString(margin + 10.5 * mm, H - 14.6 * mm, "aperta")
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(C("#93A4BD"))
            canvas.drawRightString(W - margin, H - 14 * mm, f"Session #{s['id']}  |  generated {generated}")
            canvas.setFillColor(colors.white)
            canvas.setFont(title_font, 25)
            canvas.drawString(margin, H - 28 * mm, "Driving Session Safety Report")
            canvas.setFont("Helvetica", 10)
            canvas.setFillColor(C("#C7D2E0"))
            canvas.drawString(margin, H - 35 * mm,
                              f"{s.get('driver_label') or 'Driver'}  |  {_clock(s['started_at'], '%d %b %Y')}  |  "
                              f"{_clock(s['started_at'], '%H:%M')} - {_clock(s.get('ended_at'), '%H:%M')}  |  "
                              f"{_dur(summary['duration_s'])}")
        else:
            draw_mark(canvas, margin, H - 11.6 * mm, 5 * mm, C(NAVY), C(ACCENT), colors.white)
            canvas.setFillColor(C(NAVY))
            canvas.setFont(title_font, 10)
            canvas.drawString(margin + 6 * mm, H - 9.9 * mm, "aperta")
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(C(MUTED))
            canvas.drawRightString(W - margin, H - 10 * mm,
                                   f"Session #{s['id']}  |  {s.get('driver_label') or 'Driver'}")
            canvas.setStrokeColor(C(LINE))
            canvas.line(margin, H - 12 * mm, W - margin, H - 12 * mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(C(MUTED))
        canvas.drawString(margin, 9 * mm, "Aperta - eyes open, mind on the road. Camera-based indicators only - "
                                          "not a certified safety device and not a medical assessment.")
        canvas.drawRightString(W - margin, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    story = [Spacer(1, 36 * mm)]

    # ---- risk score card + KPI tiles
    lvl = analysis["level"]
    lc = C(LEVEL_COLORS.get(lvl, MUTED))
    score_cell = [Paragraph(f'<font size="7.5" color="{MUTED}">OVERALL RISK</font>', base),
                  Paragraph(f'<font name="{title_font}" size="32" color="{LEVEL_COLORS.get(lvl, INK)}">'
                            f'{analysis["score"]:.0f}</font><font size="9" color="{MUTED}"> / 100</font>',
                            ParagraphStyle("sc", parent=base, leading=34)),
                  Paragraph(f'<font name="{title_font}" size="11" color="{LEVEL_COLORS.get(lvl, INK)}">'
                            f'{lvl.upper()}</font>', base)]
    att = m.get("avg_attention")
    tiles = [
        ("Incidents", str(analysis["incidents"])),
        ("Critical / high", f"{analysis['by_level']['critical']} / {analysis['by_level']['high']}"),
        ("Longest eye closure", _dur(analysis["longest_closure_s"]) if analysis["longest_closure_s"] else "none"),
        ("Avg alertness", "-" if att is None else f"{att:.0f} / 100"),
        ("Avg PERCLOS", "-" if m.get("avg_perclos") is None else f"{100 * m['avg_perclos']:.1f} %"),
        ("Face visible", "-" if m.get("face_visible_ratio") is None else f"{100 * m['face_visible_ratio']:.0f} %"),
    ]

    def tile(label, value):
        return [Paragraph(f'<font size="7" color="{MUTED}">{label.upper()}</font>', base),
                Paragraph(f'<font name="{title_font}" size="15">{value}</font>', ParagraphStyle("tv", parent=base, leading=17))]
    grid = Table([[tile(*tiles[0]), tile(*tiles[1]), tile(*tiles[2])],
                  [tile(*tiles[3]), tile(*tiles[4]), tile(*tiles[5])]],
                 colWidths=[(content_w - 48 * mm) / 3] * 3, rowHeights=[17 * mm, 17 * mm])
    grid.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, C(LINE)), ("INNERGRID", (0, 0), (-1, -1), 0.5, C(LINE)),
                              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    card = Table([[score_cell, grid]], colWidths=[46 * mm, content_w - 46 * mm])
    card.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), C("#F6F8FB")), ("BOX", (0, 0), (0, 0), 0.5, C(LINE)),
                              ("LINEBEFORE", (0, 0), (0, 0), 3, lc), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("LEFTPADDING", (0, 0), (0, 0), 10), ("LEFTPADDING", (1, 0), (1, 0), 6),
                              ("RIGHTPADDING", (1, 0), (1, 0), 0)]))
    story += [card, Spacer(1, 6 * mm)]

    story += [Paragraph("Summary", h2), Paragraph(analysis["summary"], lead)]
    story += [Paragraph("Session timeline", h2),
              Image(charts["timeline"], width=content_w, height=content_w * 2.6 / 7.2),
              Paragraph("Shaded areas mark incidents (colour = type); the bar along the top marks risk periods. "
                        "Alertness and fatigue are heuristic 0-100 indices derived from eye, head and phone "
                        "indicators.", small)]

    # ---- severity analysis
    story += [PageBreak(), Paragraph("Severity analysis", h2),
              Image(charts["breakdown"], width=content_w, height=content_w * 2.3 / 7.2)]

    story.append(Paragraph("Risk periods", h2))
    if analysis["risk_periods"]:
        rows = [["From", "To", "Length", "Peak", "Level", "Main causes"]]
        for p in analysis["risk_periods"]:
            rows.append([_clock(p["start"]), _clock(p["end"]), _dur(p["end"] - p["start"]), f"{p['peak']:.0f}",
                         p["level"].upper(), Paragraph(", ".join(p["reasons"]) or "low alertness", small)])
        story.append(_table(rows, [20 * mm, 20 * mm, 22 * mm, 14 * mm, 22 * mm, None], content_w, C, level_col=4))
    else:
        story.append(Paragraph("No sustained high-risk periods were found in this session.", base))

    responses = logger.responses_for(session_id)
    if responses:
        from responses import summarize
        st = summarize(responses)
        story.append(Paragraph("Response to alerts", h2))
        med = "-" if st["median_response_s"] is None else f"{st['median_response_s']:.1f} s"
        story.append(Paragraph(
            f"{st['alerts']} alerts sounded. Median response time {med}; {st['ignored']} ignored (no response "
            f"within 10 s), {st['escalated']} got worse before a response, {st['relapsed']} repeated within a "
            f"minute. Responsiveness {st['responsiveness']}/100.", base))
        rows = [["Time", "Alert", "Level", "Response", "Outcome", "Afterwards"]]
        for r in responses[:40]:
            rows.append([_clock(r["started_at"]), LABELS.get(r["event_type"], r["event_type"]), r.get("peak_level") or "",
                         "-" if r["response_s"] is None else f"{r['response_s']:.1f} s" + (" (ignored)" if r["ignored"] else ""),
                         (r.get("outcome") or "").replace("_", " "),
                         {1: "improved", 0: "not improved"}.get(r.get("improved"), "-")])
        story.append(_table(rows, [18 * mm, 40 * mm, 20 * mm, 30 * mm, 30 * mm, None], content_w, C))

    story.append(Paragraph("Incident log", h2))
    if scored:
        rows = [["#", "Time", "Incident", "Duration", "Severity", "Details"]]
        for i, e in enumerate(scored, 1):
            rows.append([str(i), _clock(e["started_at"]), LABELS.get(e["event_type"], e["event_type"]),
                         _dur(e.get("duration_s")), f"{e['risk_level'].upper()} ({e['risk_score']:.0f})",
                         Paragraph(_evidence(e), small)])
        story.append(_table(rows, [8 * mm, 18 * mm, 36 * mm, 20 * mm, 28 * mm, None], content_w, C, level_col=4))
    else:
        story.append(Paragraph("No incidents were recorded.", base))

    # ---- snapshots
    usable = []
    for sn in snaps:
        p = (Path(incidents_root) / sn["path"])
        if p.is_file():
            usable.append((sn, p))
    if usable:
        story += [PageBreak(), Paragraph("Incident snapshots", h2),
                  Paragraph("Frames captured automatically when each incident was detected or escalated.", small),
                  Spacer(1, 3 * mm)]
        by_id = {e["id"]: e for e in scored}
        cell_w = (content_w - 6 * mm) / 2
        cells = []
        for sn, p in usable[:40]:
            ev = by_id.get(sn["event_id"]) or {}
            sev = "emergency" if sn["kind"] == "emergency" else ev.get("risk_level", sn.get("severity") or "")
            cap = Paragraph(f'<b>{LABELS.get(sn["event_type"], sn["event_type"])}</b> - {sn["kind"]}<br/>'
                            f'<font color="{MUTED}">{_clock(sn["ts"], "%d %b %Y %H:%M:%S")}</font>  '
                            f'<font color="{LEVEL_COLORS.get(sev, MUTED)}"><b>{str(sev).upper()}</b></font>', small)
            cells.append([Image(str(p), width=cell_w, height=cell_w * 0.75), cap])
        rows = [cells[i:i + 2] + ([""] if len(cells[i:i + 2]) == 1 else []) for i in range(0, len(cells), 2)]
        for r in rows:
            t = Table([r], colWidths=[cell_w + 3 * mm] * 2)
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 8)]))
            story.append(KeepTogether(t))

    # ---- recommendations
    story += [PageBreak(), Paragraph("Precautions and recommendations", h2)]
    for r in analysis["recommendations"]:
        story.append(Paragraph(r, bullet, bulletText="•"))
    story += [Spacer(1, 6 * mm), Paragraph("Method and limitations", h2), Paragraph(
        "Eye state is measured from 478 MediaPipe face landmarks (eye aspect ratio) fused with the model's "
        "blink score, normalised to this driver's own learned open/closed eye levels. Head pose comes from a "
        "perspective-n-point fit; phones from an EfficientDet-Lite0 detector. Risk scores are transparent "
        "heuristics that rank moments by visual indicators - they are not a validated crash-risk model. "
        f"Measurements: {m.get('samples') or 0} samples, average processing rate "
        f"{(s.get('avg_fps') or 0):.1f} frames/s.", base)]

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=18 * mm,
                            bottomMargin=16 * mm, title=f"Aperta session {s['id']} report",
                            author="Aperta", subject="Driver drowsiness and distraction session report")
    doc.build(story, onFirstPage=header_footer, onLaterPages=header_footer)
    return buf.getvalue()


def _table(rows, widths, content_w, C, level_col=None):
    from reportlab.platypus import Table, TableStyle
    fixed = sum(w for w in widths if w)
    widths = [w if w else content_w - fixed for w in widths]
    t = Table(rows, colWidths=widths, repeatRows=1)
    style = [("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5), ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
             ("TEXTCOLOR", (0, 0), (-1, 0), C(MUTED)), ("LINEBELOW", (0, 0), (-1, 0), 0.8, C(NAVY)),
             ("LINEBELOW", (0, 1), (-1, -1), 0.3, C(LINE)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
             ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
    if level_col is not None:
        for i, r in enumerate(rows[1:], 1):
            word = str(r[level_col]).split(" ")[0].lower()
            style.append(("TEXTCOLOR", (level_col, i), (level_col, i), C(LEVEL_COLORS.get(word, INK))))
            style.append(("FONT", (level_col, i), (level_col, i), "Helvetica-Bold", 8))
    t.setStyle(TableStyle(style))
    return t
