from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Iterable

import cv2
import numpy as np
import pytesseract


TYRE_NAMES = {
    "R": "Soft",
    "Y": "Medium",
    "W": "Hard",
    "G": "Intermediate",
    "B": "Wet",
}


@dataclass
class ParsedRace:
    circuit: str
    fastest_lap_driver: str
    fastest_lap_time: str
    pole_driver: str
    pole_time: str
    driver_of_the_day: str
    results: list[dict[str, str]]
    warnings: list[str]


def _ocr(
    image: np.ndarray,
    psm: int = 7,
    whitelist: str | None = None,
    scale: int = 4,
    adaptive: bool = False,
) -> str:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if adaptive:
        processed = cv2.adaptiveThreshold(
            gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            9,
            2,
        )
    else:
        processed = gray
    processed = cv2.resize(
        processed, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC
    )
    config = f"--psm {psm}"
    if whitelist:
        config += f" -c tessedit_char_whitelist={whitelist}"
    return pytesseract.image_to_string(processed, config=config).strip()


def _normalize_time(value: str) -> str:
    value = value.strip().replace(",", ".").replace(" ", "")
    # The supplied layout is H:MM:SS,mmm. Search for the one-digit hour
    # anywhere in the OCR result so a duplicated leading "1" is discarded.
    m = re.search(r"(\d{1,2})[:.](\d{2})[:.](\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)[-1]}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    m = re.search(r"(\d):(\d{2}):(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    # Accept game-style minute:second:millisecond, e.g. 1:35:825,
    # and normalize it to minute:second.millisecond.
    # OCR can occasionally duplicate one digit in the seconds field,
    # for example 27:535,657 for the visible 27:53,657.
    m = re.search(r"(\d{1,2}):(\d{2})(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}:{m.group(3)}.{m.group(4)}"
    m = re.search(r"(\d{1,2}):(\d{3})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)[:2]}.{m.group(3)}"
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    m = re.search(r"(\d{1,2}):(\d{2})[.,](\d{3})", value)
    if m:
        return f"{m.group(1)}:{m.group(2)}.{m.group(3)}"
    return ""


def _read_time_candidates(image: np.ndarray) -> list[tuple[str, int]]:
    """Read a finish/lap time through several OCR preprocessors."""
    if image.size == 0:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    variants = [
        ("median", cv2.medianBlur(gray, 3), 2),
        ("threshold", cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1], 4),
        ("adaptive", cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 5), 4),
        ("median210", cv2.threshold(cv2.medianBlur(gray, 3), 210, 255, cv2.THRESH_BINARY)[1], 3),
        ("gaussian170", cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 170, 255, cv2.THRESH_BINARY)[1], 4),
        ("gray", gray, 1),
    ]
    candidates: list[tuple[str, int]] = []
    for _, processed, weight in variants:
        for psm in (7, 6):
            text = pytesseract.image_to_string(
                cv2.resize(processed, None, fx=7, fy=7, interpolation=cv2.INTER_CUBIC),
                config=f"--psm {psm} -c tessedit_char_whitelist=0123456789:,."
            ).strip()
            normalized = _normalize_time(text)
            if normalized:
                candidates.append((normalized, weight))
                break
    return candidates

def _cohere_result_times(rows: list[dict[str, str]], candidates_by_row: list[list[tuple[str, int]]]) -> None:
    """Use the winner row as the race-time prefix anchor, then preserve finish order."""
    if not rows:
        return

    def parts(value: str) -> tuple[int, int, int, int] | None:
        match = re.fullmatch(r"(\d):(\d{2}):(\d{2})\.(\d{3})", value)
        if not match:
            return None
        return (
            int(match.group(1)),
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
        )

    if not candidates_by_row or not candidates_by_row[0]:
        return

    first_valid = []
    for value, weight in candidates_by_row[0]:
        parsed = parts(value)
        if parsed:
            first_valid.append((weight, parsed, value))
    if not first_valid:
        return

    first_valid.sort(key=lambda item: item[0], reverse=True)
    anchor = first_valid[0][1]
    prefix = (anchor[0], anchor[1])
    prefix_text = f"{prefix[0]}:{prefix[1]:02d}:"

    for row, candidates in zip(rows, candidates_by_row):
        valid = []
        for value, weight in candidates:
            parsed = parts(value)
            if parsed:
                valid.append((weight, parsed))
        if not valid:
            continue

        same_prefix = [
            item for item in valid
            if item[1][0] == prefix[0] and item[1][1] == prefix[1]
        ]
        pool = same_prefix or valid
        _, parsed = max(pool, key=lambda item: item[0])
        row["time"] = f"{prefix_text}{parsed[2]:02d}.{parsed[3]:03d}"


def _reconcile_race_times_and_gaps(
    rows: list[dict[str, str]],
    gap_candidates_by_row: list[list[tuple[float, int]]],
) -> None:
    """Use full-row OCR plus the displayed Gap column to reconcile both fields."""
    def to_ms(value: str) -> int | None:
        match = re.fullmatch(r"(\d+):(\d{2}):(\d{2})\.(\d{3})", value.strip())
        if not match:
            return None
        return (
            int(match.group(1)) * 3_600_000
            + int(match.group(2)) * 60_000
            + int(match.group(3)) * 1_000
            + int(match.group(4))
        )

    def from_ms(value: int) -> str:
        return f"{value / 1000:.3f}"

    times = [to_ms(row.get("time", "")) for row in rows]
    winner_ms = next((value for value in times if value is not None), None)
    if winner_ms is None:
        return

    for index, value in enumerate(times):
        if value is None:
            continue
        inferred_gap = max(0, value - winner_ms)
        candidates = gap_candidates_by_row[index] if index < len(gap_candidates_by_row) else []

        if candidates:
            # Prefer the OCR gap that is numerically closest to the finish-time
            # difference. This fixes cases like "412,521" -> "+12,521".
            chosen_gap, _ = min(
                candidates,
                key=lambda item: abs(int(round(item[0] * 1000)) - inferred_gap),
            )
            gap_ms = max(0, int(round(chosen_gap * 1000)))
        else:
            gap_ms = inferred_gap

        rows[index]["gap"] = f"+{from_ms(gap_ms)}"
        if index == 0:
            continue

        rows[index]["time"] = _format_time_ms(winner_ms + gap_ms)


def _format_time_ms(total_ms: int) -> str:
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1_000)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _read_gap_candidates(image: np.ndarray) -> list[str]:
    """Read displayed FGC gaps through multiple OCR passes."""
    if image.size == 0:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    variants = [
        gray,
        cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1],
        cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 170, 255, cv2.THRESH_BINARY)[1],
        cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 31, 5
        ),
    ]
    candidates: list[str] = []
    for processed in variants:
        enlarged = cv2.resize(
            processed, None, fx=7, fy=7, interpolation=cv2.INTER_CUBIC
        )
        for psm in (7, 6):
            text = pytesseract.image_to_string(
                enlarged,
                config=(
                    f"--psm {psm} "
                    "-c tessedit_char_whitelist=0123456789:,.+-Laps"
                ),
            ).strip()
            normalized = _normalize_gap(text)
            if normalized and normalized not in candidates:
                candidates.append(normalized)
    return candidates


def _normalize_gap(value: str) -> str:
    value = value.strip().replace(",", ".")
    m = re.search(r"\+\s*(\d+(?:\.\d{3})?)\s*Laps?", value, re.I)
    if m:
        return f"+{m.group(1)} Laps"
    m = re.search(r"\+\s*(\d+)[.,](\d{3})", value)
    if m:
        return f"+{m.group(1)}.{m.group(2)}"
    return ""


def _canonicalize(raw: str, choices: Iterable[str] | None, threshold: float = 0.88) -> str:
    raw = re.sub(r"\s+", " ", raw).strip()
    if not raw or not choices:
        return ""
    choices = [str(choice).strip() for choice in choices if str(choice).strip()]
    if not choices:
        return ""
    def norm(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "", value.casefold())
    raw_tokens = raw.split()
    candidates = [raw]
    for width in range(1, min(4, len(raw_tokens)) + 1):
        for start in range(0, len(raw_tokens) - width + 1):
            candidates.append(" ".join(raw_tokens[start:start + width]))
    best_name, best_score = "", 0.0
    for candidate in candidates:
        candidate_norm = norm(candidate)
        if not candidate_norm:
            continue
        for choice in choices:
            score = difflib.SequenceMatcher(None, candidate_norm, norm(choice)).ratio()
            if score > best_score:
                best_score, best_name = score, choice
    return best_name if best_score >= threshold else ""


def _detect_table_columns(
    image: np.ndarray,
    first_line_y: int,
    row_step: int | None = None,
    require_grid: bool = True,
) -> dict[str, tuple[int, int]] | None:
    """Detect row OCR crops from the table's own header anchors."""
    h, w = image.shape[:2]
    # Search a generous band above the table. Screenshot crops can place the
    # header farther from the first row separator than the old fixed band.
    cadence = row_step or max(45, h // 30)
    header_height = max(120, min(int(h * 0.38), int(cadence * 5.0)))
    top = max(0, first_line_y - header_height)
    header = image[top:max(top + 20, first_line_y - 2), :]

    variants = [header]
    gray = cv2.cvtColor(header, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants.extend([binary, cv2.bitwise_not(binary)])

    aliases = {
        "pos": ("pos", "position"),
        "name": ("name", "driver"),
        "team": ("team", "taam"),
        "grid": ("grid", "getd"),
        "time": ("time", "titre", "lap"),
        "gap": ("gap", "delta", "interval", "difference", "diff"),
        "stops": ("stops", "stop", "tyres", "tyre", "tires", "tire"),
    }
    found: dict[str, float] = {}

    # PSM 6 is important here because the result header is a single horizontal
    # row. PSM 11 is retained as a fallback for layouts where the header wraps.
    for variant in variants:
        for psm in (6, 11):
            data = pytesseract.image_to_data(
                cv2.resize(variant, None, fx=6, fy=6, interpolation=cv2.INTER_CUBIC),
                config=f"--psm {psm}",
                output_type=pytesseract.Output.DICT,
            )
            for i, raw in enumerate(data.get("text", [])):
                token = re.sub(r"[^a-z]", "", raw.casefold())
                if not token:
                    continue
                try:
                    conf = float(data["conf"][i])
                except (TypeError, ValueError):
                    conf = -1
                if conf < 10:
                    continue
                x = (float(data["left"][i]) + float(data["width"][i]) / 2) / 6
                for key, names in aliases.items():
                    if token in names or difflib.get_close_matches(token, names, n=1, cutoff=0.62):
                        absolute_y = top + (float(data["top"][i]) + float(data["height"][i]) / 2) / 6
                        distance = abs(first_line_y - absolute_y)
                        prev_distance = found.get("__" + key)
                        if key not in found or prev_distance is None or distance < prev_distance:
                            found[key] = x
                            found["__" + key] = distance
                        break

    found = {key: value for key, value in found.items() if not key.startswith("__")}
    required = ("pos", "name", "time", "gap") + (("grid",) if require_grid else ())

    # Last structural fallback: OCR the entire area above the table. This is
    # still screenshot-derived; it only relaxes where the header is located.
    if not all(key in found for key in required):
        full_header = image[:max(1, first_line_y - 2), :]
        data = pytesseract.image_to_data(
            cv2.resize(full_header, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC),
            config="--psm 11",
            output_type=pytesseract.Output.DICT,
        )
        fallback: dict[str, tuple[float, float]] = {}
        for i, raw in enumerate(data.get("text", [])):
            token = re.sub(r"[^a-z]", "", raw.casefold())
            if not token:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1
            if conf < 8:
                continue
            x = (float(data["left"][i]) + float(data["width"][i]) / 2) / 5
            y = (float(data["top"][i]) + float(data["height"][i]) / 2) / 5
            distance = abs(first_line_y - y)
            for key, names in aliases.items():
                if token in names or difflib.get_close_matches(token, names, n=1, cutoff=0.58):
                    previous = fallback.get(key)
                    if previous is None or distance < previous[0]:
                        fallback[key] = (distance, x)
        for key, (_, x) in fallback.items():
            found.setdefault(key, x)

    if not all(key in found for key in required):
        return None

    bounds: dict[str, tuple[int, int]] = {}

    # Pos is a real screenshot column, not a synthetic row index. Keep its crop
    # strictly between the Pos anchor and the Name anchor so OCR reads the
    # displayed classification number/label from the image.
    pos_gap = max(12.0, found["name"] - found["pos"])
    bounds["pos"] = (
        max(0, int(found["pos"] - 0.30 * pos_gap)),
        min(w, int(found["pos"] + 0.34 * pos_gap)),
    )

    # Header labels are anchors. Row text is offset slightly from the labels:
    # driver names start to the right of "Name", team text starts just left of
    # "Team", etc. Derive those offsets from neighboring header spacing.
    def span(key: str, previous: str, next_key: str, left_ratio: float, right_ratio: float) -> tuple[int, int]:
        x = found[key]
        prev_x = found[previous]
        next_x = found[next_key]
        left = x - left_ratio * (x - prev_x) if previous else x + left_ratio * (next_x - x)
        right = next_x - right_ratio * (next_x - x)
        return max(0, int(left)), min(w, int(right))

    next_anchor = "grid" if "grid" in found else "time"
    if "team" in found:
        bounds["name"] = (
            max(0, int(found["name"] + 0.17 * (found["team"] - found["name"]))),
            min(w, int(found["team"] - 0.10 * (found[next_anchor] - found["team"]))),
        )
        bounds["team"] = (
            max(0, int(found["team"] - 0.10 * (found[next_anchor] - found["team"]))),
            min(w, int(found[next_anchor] - 0.10 * (found["time"] - found[next_anchor]))),
        )
    else:
        bounds["name"] = (
            max(0, int(found["name"] + 0.10 * (found[next_anchor] - found["name"]))),
            min(w, int(found["name"] + 0.45 * (found[next_anchor] - found["name"]))),
        )

    if "grid" in found:
        bounds["grid"] = (
            max(0, int(found["grid"] - 0.15 * (found["time"] - found["grid"]))),
            min(w, int(found["time"] - 0.20 * (found["time"] - found["grid"]))),
        )
    bounds["time"] = (
        max(0, int(found["time"] - 0.25 * (found["gap"] - found["time"]))),
        min(w, int(found["gap"] - 0.10 * (found["gap"] - found["time"]))),
    )
    if "stops" in found:
        bounds["gap"] = (
            max(0, int(found["gap"] - 0.10 * (found["gap"] - found["time"]))),
            min(w, int(found["stops"] - 0.10 * (found["stops"] - found["gap"]))),
        )
        bounds["stops"] = (
            max(0, int(found["stops"] - 0.10 * (found["stops"] - found["gap"]))),
            w,
        )
    else:
        bounds["gap"] = (
            max(0, int(found["gap"] - 0.10 * (found["gap"] - found["time"]))),
            w,
        )

    # Driver number sits between Pos and Name. It is auxiliary; the driver name
    # crop deliberately starts after this area so the number cannot contaminate it.
    if "pos" in found:
        bounds["driver_number"] = (
            max(0, int(found["name"] - 0.55 * (found["name"] - found["pos"]))),
            int(found["name"] - 0.05 * (found["name"] - found["pos"])),
        )

    return bounds




def _detect_row_lines(image: np.ndarray) -> list[int]:
    """Detect horizontal table boundaries without relying on separator colour."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape

    candidates_all: list[int] = []
    # Real screenshots can have faint/anti-aliased separators. Use several
    # edge thresholds and shorter horizontal kernels; the old 20%-width kernel
    # routinely missed the table when the screenshot was cropped/compressed.
    for percentile in (86, 90, 94):
        gradient = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        magnitude = np.abs(gradient)
        threshold = max(10.0, float(np.percentile(magnitude, percentile)))
        edges = (magnitude >= threshold).astype(np.uint8) * 255
        for width_ratio in (0.08, 0.14, 0.20):
            kernel_width = max(12, int(w * width_ratio))
            horizontal = cv2.morphologyEx(
                edges,
                cv2.MORPH_OPEN,
                cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_width, 1)),
            )
            row_counts = np.count_nonzero(horizontal, axis=1)
            candidates = np.where(row_counts >= max(8, int(w * 0.06)))[0]
            candidates_all.extend(int(y) for y in candidates)

    if not candidates_all:
        return []

    candidates_all.sort()
    groups: list[list[int]] = []
    for y in candidates_all:
        if not groups or y > groups[-1][-1] + 2:
            groups.append([y])
        else:
            groups[-1].append(y)

    raw_lines = []
    for group in groups:
        # A line detected by several variants gets a larger group; the median
        # is more stable than the old arithmetic mean on anti-aliased edges.
        raw_lines.append(int(np.median(group)))
    raw_lines = [y for y in raw_lines if y > h * 0.10]

    merged: list[int] = []
    for y in raw_lines:
        if not merged or y - merged[-1] > max(5, int(h * 0.004)):
            merged.append(y)
        else:
            merged[-1] = int(round((merged[-1] + y) / 2))

    if len(merged) < 2:
        return merged

    # Keep only lines participating in the regular table cadence. Text/graphical
    # noise tends to be isolated and does not repeat at the row interval.
    diffs = np.diff(merged)
    positive = diffs[diffs > 0]
    if len(positive) >= 2:
        cadence = float(np.median(positive))
        if cadence > 0:
            filtered = [merged[0]]
            for y in merged[1:]:
                gap = y - filtered[-1]
                if 0.45 * cadence <= gap <= 1.8 * cadence:
                    filtered.append(y)
                elif gap > 1.8 * cadence:
                    # Preserve the new line; _select_table_boundaries will
                    # decide whether an edge/extra line should be removed.
                    filtered.append(y)
            merged = filtered

    return merged



def _select_table_boundaries(
    lines: list[int],
    expected_rows: int | None,
    image_height: int,
) -> list[int]:
    """Select result-table boundaries from row geometry; roster count is validation only."""
    if not lines:
        return []

    cleaned = sorted(set(int(y) for y in lines if 0 < int(y) < image_height))
    if len(cleaned) <= 2:
        return cleaned

    # FGC has a very regular row cadence. Remove an isolated border/noise line
    # at either edge when it breaks that cadence; only recover a missing table
    # edge from the observed cadence, never a driver/result value.
    diffs = np.diff(cleaned)
    positive = diffs[diffs > 0]
    if len(positive):
        median = float(np.median(positive))
        if median > 0:
            while len(cleaned) > 2 and cleaned[1] - cleaned[0] > median * 1.45:
                cleaned = cleaned[1:]
            while len(cleaned) > 2 and cleaned[-1] - cleaned[-2] > median * 1.45:
                cleaned = cleaned[:-1]

    if expected_rows and expected_rows > 0:
        target = expected_rows + 1

        # First prefer an actually observed contiguous window.
        if len(cleaned) >= target:
            best_window = None
            best_score = float('inf')
            for start_idx in range(0, len(cleaned) - target + 1):
                window = cleaned[start_idx:start_idx + target]
                window_diffs = np.diff(window)
                if len(window_diffs) != expected_rows or np.any(window_diffs <= 0):
                    continue
                cadence = float(np.median(window_diffs))
                if cadence <= 0:
                    continue
                deviation = float(np.mean(np.abs(window_diffs - cadence))) / cadence
                score = deviation + start_idx * 0.0005
                if score < best_score:
                    best_score = score
                    best_window = window
            if best_window is not None:
                return best_window

        # If exactly one table border is missed, recover that border from the
        # repeated row cadence. This is geometry only: no driver/result value
        # is invented. Prefer adding the missing edge rather than shifting all
        # OCR rows by one.
        if len(cleaned) == target - 1 and len(cleaned) >= 3:
            cadence = float(np.median(np.diff(cleaned)))
            if cadence > 0:
                top_candidate = int(round(cleaned[0] - cadence))
                bottom_candidate = int(round(cleaned[-1] + cadence))
                top_ok = top_candidate > image_height * 0.10
                bottom_ok = bottom_candidate < image_height * 0.98
                if top_ok and not bottom_ok:
                    return [top_candidate] + cleaned
                if bottom_ok and not top_ok:
                    return cleaned + [bottom_candidate]
                if top_ok and bottom_ok:
                    # The table normally occupies the lower portion after its
                    # header, so use the side with the smaller edge margin.
                    top_margin = cleaned[0] - top_candidate
                    bottom_margin = image_height - cleaned[-1]
                    if top_margin >= bottom_margin:
                        return [top_candidate] + cleaned
                    return cleaned + [bottom_candidate]

    return cleaned

def _classify_marker(image: np.ndarray, center_x: int, center_y: int) -> str | None:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    yy, xx = np.ogrid[:image.shape[0], :image.shape[1]]
    radius = (xx - center_x) ** 2 + (yy - center_y) ** 2
    mask = (radius >= 5 ** 2) & (radius <= 10 ** 2)
    pixels = hsv[mask]
    if len(pixels) == 0:
        return None

    hue = pixels[:, 0]
    saturation = pixels[:, 1]
    value = pixels[:, 2]
    counts = {
        "R": int(np.sum(((hue < 10) | (hue > 170)) & (saturation > 100) & (value > 100))),
        # Medium yellow is frequently less saturated after screenshot compression.\n        "Y": int(np.sum((hue >= 10) & (hue < 48) & (saturation > 45) & (value > 100))),
        "G": int(np.sum((hue >= 40) & (hue < 90) & (saturation > 80) & (value > 80))),
        "B": int(np.sum((hue >= 90) & (hue < 140) & (saturation > 80) & (value > 80))),
        "W": int(np.sum((saturation < 70) & (value > 160))),
    }
    code, strength = max(counts.items(), key=lambda item: item[1])
    return TYRE_NAMES[code] if strength >= 5 else None


def _classify_tyres(image: np.ndarray, y1: int, y2: int, x_range: tuple[int, int] | None = None) -> list[str]:
    """Detect tyre markers from per-compound connected components."""
    x1, x2 = x_range or (int(image.shape[1] * 0.86), int(image.shape[1] * 0.99))
    crop = image[y1:y2, max(0, x1):min(image.shape[1], x2)]
    if crop.size == 0:
        return []

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    masks = {
        "R": (((hue < 12) | (hue > 168)) & (sat > 65) & (val > 90)),
        "Y": ((hue >= 8) & (hue < 52) & (sat > 35) & (val > 90)),
        "G": ((hue >= 38) & (hue < 95) & (sat > 55) & (val > 75)),
        "B": ((hue >= 90) & (hue < 145) & (sat > 55) & (val > 75)),
        "W": ((sat < 85) & (val > 165)),
    }

    detections = []
    for code, raw in masks.items():
        mask = raw.astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
        for label in range(1, count):
            area = int(stats[label, cv2.CC_STAT_AREA])
            cw = int(stats[label, cv2.CC_STAT_WIDTH])
            ch = int(stats[label, cv2.CC_STAT_HEIGHT])
            if area < 30 or cw < 8 or ch < 8:
                continue
            if cw > max(32, crop.shape[1] // 3) or ch > max(32, crop.shape[0] - 1):
                continue
            aspect = cw / max(ch, 1)
            if aspect < 0.65 or aspect > 1.5:
                continue
            cx, cy = centroids[label]
            detections.append((float(cx), float(cy), code, area))

    if not detections:
        return []

    priority = {"Y": 5, "R": 4, "G": 3, "B": 2, "W": 1}
    merged = []
    for cx, cy, code, area in sorted(detections, key=lambda d: (d[0], -d[3])):
        found = None
        for i, (mx, my, mc, ma) in enumerate(merged):
            if abs(cx - mx) <= max(4, crop.shape[1] * 0.018) and abs(cy - my) <= max(5, crop.shape[0] * 0.45):
                found = i
                break
        if found is None:
            merged.append((cx, cy, code, area))
        elif priority.get(code, 0) > priority.get(merged[found][2], 0):
            merged[found] = (cx, cy, code, area)

    return [TYRE_NAMES[code] for _, _, code, _ in sorted(merged, key=lambda d: d[0])]



def _parse_header(
    image: np.ndarray,
    known_drivers: Iterable[str] | None = None,
    first_line_y: int | None = None,
) -> tuple[str, str, str, str, str, str]:
    h, w = image.shape[:2]
    table_y = first_line_y if first_line_y is not None else int(h * 0.70)
    header = image[:max(1, table_y - 2), :]

    gray = cv2.cvtColor(header, cv2.COLOR_BGR2GRAY)
    variants = [header]
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    variants.extend([binary, cv2.bitwise_not(binary)])
    anchors: dict[str, tuple[int, int, int, int]] = {}

    for variant in variants:
        data = pytesseract.image_to_data(
            cv2.resize(variant, None, fx=5, fy=5, interpolation=cv2.INTER_CUBIC),
            config="--psm 11",
            output_type=pytesseract.Output.DICT,
        )
        for i, raw in enumerate(data.get("text", [])):
            token = re.sub(r"[^a-z]", "", raw.casefold())
            if not token:
                continue
            try:
                conf = float(data["conf"][i])
            except (TypeError, ValueError):
                conf = -1
            if conf < 10:
                continue
            x = int(float(data["left"][i]) / 5)
            y = int(float(data["top"][i]) / 5)
            ww = int(float(data["width"][i]) / 5)
            hh = int(float(data["height"][i]) / 5)
            if token in {"fastest", "lap"} and "fast" not in anchors:
                anchors["fast"] = (x, y, ww, hh)
            elif token == "pole" and "pole" not in anchors:
                anchors["pole"] = (x, y, ww, hh)
            elif token == "driver" and "dotd" not in anchors:
                anchors["dotd"] = (x, y, ww, hh)

    def crop_from_anchor(anchor_key: str) -> np.ndarray:
        if anchor_key not in anchors:
            return np.empty((0, 0, 3), dtype=np.uint8)
        x, y, ww, hh = anchors[anchor_key]
        next_x = w
        for key, (ox, _, _, _) in anchors.items():
            if key != anchor_key and ox > x:
                next_x = min(next_x, ox - 4)
        right = max(x + ww + 8, next_x)
        bottom = min(table_y, y + max(100, int(h * 0.12)))
        return image[max(0, y):bottom, max(0, x - 6):min(w, right)]

    def extract_driver(anchor_key: str) -> str:
        crop = crop_from_anchor(anchor_key)
        if crop.size == 0:
            return ""
        text = _ocr(crop, psm=6, scale=5)
        text = re.sub(r"(?i)^.*?fastest\s+lap\s*:?-?\s*", "", text).strip()
        text = re.sub(r"(?i)^.*?pole\s*:?-?\s*", "", text).strip()
        text = re.sub(r"(?i)^.*?driver\s+of\s+the\s+day\s*:?-?\s*", "", text).strip()
        text = re.sub(r"\d+:\d{2}(?::\d{2})?[,:.]\d{3}.*$", "", text).strip(" :-|")
        return _canonicalize(text, known_drivers)

    def extract_time(anchor_key: str) -> str:
        crop = crop_from_anchor(anchor_key)
        if crop.size == 0:
            return ""
        text = _ocr(crop, psm=6, scale=6, whitelist="0123456789:,.")
        return _normalize_time(text)

    circuit_crop = header[:max(1, int(table_y * 0.35)), :max(1, int(w * 0.55))]
    circuit_text = _ocr(circuit_crop, psm=6, scale=5)
    circuit = circuit_text.splitlines()[0].strip() if circuit_text else ""

    fast_driver = extract_driver("fast")
    pole_driver = extract_driver("pole")
    dotd = extract_driver("dotd")
    fast_time = extract_time("fast")
    pole_time = extract_time("pole")

    return circuit, fast_driver, fast_time, pole_driver, pole_time, dotd




def parse_race_image(
    image_bytes: bytes,
    known_drivers: Iterable[str] | None = None,
    known_teams: Iterable[str] | None = None,
    session_type: str = "RACE",
) -> ParsedRace:
    image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Gambar tidak bisa dibaca.")

    lines = _detect_row_lines(image)
    if len(lines) < 2:
        raise ValueError("Format screenshot tidak dikenali: garis tabel hasil race tidak ditemukan.")

    h, w = image.shape[:2]
    rows: list[dict[str, str]] = []
    roster_drivers = [str(d).strip() for d in (known_drivers or []) if str(d).strip()]
    # FGC result tables in Vreeo are fixed at 12 classified drivers per division.
    # Roster data validates identity; it must not manufacture an extra OCR row.
    expected_rows = min(12, len(dict.fromkeys(roster_drivers))) if roster_drivers else 12
    boundaries = _select_table_boundaries(lines, expected_rows, h)
    row_step = int(np.median(np.diff(boundaries))) if len(boundaries) > 1 else None
    session_type = str(session_type or "RACE").upper()
    columns = _detect_table_columns(
        image,
        boundaries[0],
        row_step,
        require_grid=session_type != "QUALIFICATION",
    ) if boundaries else None
    if columns is None:
        raise ValueError("Header tabel hasil tidak berhasil dibaca dari gambar; posisi kolom tidak lagi diambil dari hardcode.")
    row_warnings: list[str] = []
    time_candidates_by_row: list[list[tuple[str, int]]] = []
    gap_candidates_by_row: list[list[tuple[float, int]]] = []

    for index in range(len(boundaries) - 1):
        y1 = boundaries[index] + 2
        y2 = boundaries[index + 1] - 2
        if y2 - y1 < 20:
            continue

        number_crop = image[y1:y2, columns["driver_number"][0]:columns["driver_number"][1]] if "driver_number" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        pos_crop = image[y1:y2, columns["pos"][0]:columns["pos"][1]] if "pos" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        name_crop = image[y1:y2, columns["name"][0]:columns["name"][1]]
        team_crop = image[y1:y2, columns["team"][0]:columns["team"][1]] if "team" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        grid_crop = image[y1:y2, columns["grid"][0]:columns["grid"][1]] if "grid" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        time_crop = image[y1:y2, columns["time"][0]:columns["time"][1]]
        gap_crop = image[y1:y2, columns["gap"][0]:columns["gap"][1]]

        driver_number = _ocr(number_crop, psm=10, whitelist="0123456789", scale=4) if number_crop.size else ""
        if not re.fullmatch(r"\d{1,3}", driver_number):
            driver_number = ""

        raw_pos = _ocr(pos_crop, psm=10, whitelist="0123456789DNF", scale=4) if pos_crop.size else ""
        raw_pos = re.sub(r"[^0-9A-Za-z]", "", raw_pos).upper()
        displayed_pos = raw_pos if re.fullmatch(r"\d{1,2}", raw_pos) else ""
        displayed_status = "DNF" if raw_pos == "DNF" else ""

        raw_name = _ocr(name_crop, psm=7, scale=5)
        driver = _canonicalize(raw_name, known_drivers, threshold=0.86)
        if not driver and name_crop.size:
            # Italic/anti-aliased text can disappear in the normal grayscale OCR.
            # Retry with adaptive thresholding before raising a parser warning.
            for psm in (7, 13):
                retry = _ocr(name_crop, psm=psm, scale=5, adaptive=True)
                driver = _canonicalize(retry, known_drivers, threshold=0.86)
                if driver:
                    break
        if not driver:
            # Never pass unverified OCR text through as a driver when an event roster exists.
            # Driver identity is the primary key for importing results.
            driver = ""

        raw_team = _ocr(team_crop, psm=6, scale=4) if team_crop.size else ""
        team = _canonicalize(raw_team, known_teams)
        if not team and team_crop.size:
            for psm in (7, 13):
                retry = _ocr(team_crop, psm=psm, scale=4, adaptive=True)
                team = _canonicalize(retry, known_teams)
                if team:
                    break
        if not team:
            team = "" if known_teams else re.sub(r"\s+", " ", raw_team).strip()
        grid = _ocr(grid_crop, psm=6, whitelist="0123456789", scale=5) if grid_crop.size else ""
        if not re.fullmatch(r"\d{1,2}", grid):
            grid = ""

        time_candidates = _read_time_candidates(time_crop)
        time_candidates_by_row.append(time_candidates)
        raw_time = time_candidates[0][0] if time_candidates else ""

        gap_candidates = _read_gap_candidates(gap_crop)
        parsed_gap_candidates: list[tuple[float, int]] = []
        for gap_value in gap_candidates:
            match = re.search(r"(\d+(?:\.\d{3})?)", gap_value)
            if match:
                parsed_gap_candidates.append((float(match.group(1)), 2))
        gap_candidates_by_row.append(parsed_gap_candidates)
        raw_gap = gap_candidates[0] if gap_candidates else ""

        # Row-level fallback: if a narrow column crop misses text because of
        # anti-aliasing/italic rendering, OCR the complete row and recover the
        # known team/time from the same visual row. This is a fallback only.
        # Full-row OCR is materially better for the FGC time/gap pair because
        # the columns are narrow and the font is anti-aliased.
        full_row = _ocr(image[y1:y2, :], psm=6, scale=4)
        if not team:
            team = _canonicalize(full_row, known_teams, threshold=0.72)
        time_match = re.search(r"\b\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3,4}\b", full_row)
        if time_match:
            normalized_full_time = _normalize_time(time_match.group(0))
            if normalized_full_time:
                time_candidates_by_row[index].insert(0, (normalized_full_time, 8))
                raw_time = normalized_full_time

        if time_match:
            after_time = full_row[time_match.end():]
            gap_match = re.search(r"(?:\+\s*)?(\d+)[.,](\d{3})(?:\s*Laps?)?", after_time, re.I)
            if gap_match:
                full_gap = float(f"{gap_match.group(1)}.{gap_match.group(2)}")
                gap_candidates_by_row[index].insert(0, (full_gap, 8))
                raw_gap = f"+{full_gap:.3f}"

        # FGC displays the leader's delta as a placeholder rather than a
        # numeric value. Normalize that to zero so the Gap column is never blank.
        if not raw_gap and index == 0:
            raw_gap = "+0.000"
        elif index == 0 and re.search(r"\+\s*[-_:]+", raw_gap):
            raw_gap = "+0.000"

        # Position/status must come from the screenshot. The previous parser
        # invented finishing positions from OCR row order, which breaks as soon
        # as the game table contains DNF/classification gaps.
        is_dnf = bool(
            displayed_status
            or re.search(r"\bDNF\b|Laps", raw_time, re.I)
            or re.search(r"\bDNF\b", raw_gap, re.I)
        )
        if is_dnf:
            status = "DNF"
            pos = displayed_pos or "DNF"
            time = _normalize_gap(raw_time)
            gap = _normalize_gap(raw_gap)
        else:
            status = "FINISHED"
            pos = displayed_pos
            time = _normalize_time(raw_time)
            gap = _normalize_gap(raw_gap)

        tyre_range = columns.get("stops")
        if tyre_range:
            # FGC's first tyre marker sits roughly 20-40 px left of the
            # structural Stops anchor. Use a fixed geometry gutter around that
            # anchor; never infer the division/theme from its color.
            tyre_range = (max(0, tyre_range[0] - 60), min(w, tyre_range[1]))
        elif "gap" in columns:
            # Header OCR can miss "Stops"; the marker column is still the
            # rightmost table column after Gap.
            tyre_range = (min(w, columns["gap"][1] + 12), w)
        tyres = ", ".join(_classify_tyres(image, y1, y2, tyre_range)) if session_type in {"RACE", "SPRINT", "QUALIFICATION"} else ""

        if not pos:
            row_warnings.append(f"Baris {index + 1}: posisi hasil tidak terbaca.")
        if not driver:
            row_warnings.append(f"Baris {index + 1}: nama driver tidak terbaca.")
        elif known_drivers and driver not in known_drivers:
            row_warnings.append(
                f"Baris {index + 1}: nama driver tidak cocok dengan roster event — gunakan Edit Driver."
            )
        if not team:
            row_warnings.append(f"Baris {index + 1}: team tidak terbaca.")
        if status == "FINISHED" and not time:
            row_warnings.append(f"Baris {index + 1}: waktu finish tidak terbaca.")
        if session_type in {"RACE", "SPRINT", "QUALIFICATION"} and not tyres:
            row_warnings.append(f"Baris {index + 1}: tyre tidak terbaca.")

        rows.append({
            "pos": pos,
            "driver_number": driver_number,
            "driver": driver,
            "team": team,
            "grid": grid,
            "time": time,
            "gap": gap,
            "status": status,
            "tyres": tyres,
        })

    if session_type in {"RACE", "SPRINT"}:
        _cohere_result_times(rows, time_candidates_by_row)
        _reconcile_race_times_and_gaps(rows, gap_candidates_by_row)

    if session_type == "RACE":
        circuit, fast_driver, fast_time, pole_driver, pole_time, dotd = _parse_header(
            image, known_drivers, boundaries[0] if boundaries else None
        )
    else:
        circuit, fast_driver, fast_time, pole_driver, pole_time, dotd = "", "", "", "", "", ""

    if session_type == "QUALIFICATION":
        for row in rows:
            if row.get("pos", "").isdigit() and not row.get("grid"):
                row["grid"] = row["pos"]

    warnings: list[str] = []
    if not rows:
        warnings.append("Tidak ada baris hasil yang berhasil dibaca dari gambar.")
    if session_type == "RACE":
        if not circuit:
            warnings.append("Nama race/circuit tidak terbaca.")
        if not fast_driver or not fast_time:
            warnings.append("Fastest Lap tidak terbaca lengkap.")
        if not pole_driver or not pole_time:
            warnings.append("Pole tidak terbaca lengkap.")
        if not dotd:
            warnings.append("Driver of the Day tidak terbaca.")
    warnings.extend(row_warnings)

    drivers = [row["driver"] for row in rows if row["driver"]]
    if len(drivers) != len(rows):
        warnings.append("Ada driver yang belum berhasil dicocokkan ke roster — gunakan Edit Driver.")
    if len(set(name.casefold() for name in drivers)) != len(drivers):
        warnings.append("Ada nama driver duplikat hasil OCR — periksa dengan Edit Driver.")

    if roster_drivers:
        roster_keys = {name.casefold() for name in roster_drivers}
        parsed_keys = {name.casefold() for name in drivers}
        if len(rows) != len(roster_keys):
            warnings.append(
                f"Jumlah baris hasil tidak cocok roster: terbaca {len(rows)}, seharusnya {len(roster_keys)} driver."
            )
        missing = sorted(roster_keys - parsed_keys)
        extra = sorted(parsed_keys - roster_keys)
        if missing:
            warnings.append("Driver roster yang belum terbaca: " + ", ".join(missing[:8]) + ".")
        if extra:
            warnings.append("Driver di luar roster event: " + ", ".join(extra[:8]) + ".")

    return ParsedRace(
        circuit=circuit,
        fastest_lap_driver=fast_driver,
        fastest_lap_time=fast_time,
        pole_driver=pole_driver,
        pole_time=pole_time,
        driver_of_the_day=dotd,
        results=rows,
        warnings=warnings,
    )
