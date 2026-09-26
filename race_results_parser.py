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
    """Resolve OCR time noise using repeated table prefix and finish order."""
    if not rows:
        return

    def parts(value: str) -> tuple[int, int, int] | None:
        match = re.fullmatch(r"(\d):(\d{2}):(\d{2})\.(\d{3})", value)
        if not match:
            return None
        return int(match.group(2)), int(match.group(3)), int(match.group(4))

    votes: dict[tuple[int, int], int] = {}
    for candidates in candidates_by_row:
        seen: set[tuple[int, int]] = set()
        for value, weight in candidates:
            match = re.fullmatch(r"(\d):(\d{2}):(\d{2})\.(\d{3})", value)
            if not match:
                continue
            prefix = (int(match.group(1)), int(match.group(2)))
            if prefix in seen:
                continue
            seen.add(prefix)
            votes[prefix] = votes.get(prefix, 0) + weight

    if not votes:
        return

    prefix, _ = max(votes.items(), key=lambda item: item[1])
    supported_rows = sum(
        1
        for candidates in candidates_by_row
        if any(value.startswith(f"{prefix[0]}:{prefix[1]:02d}:") for value, _ in candidates)
    )
    if supported_rows < max(3, int(len(rows) * 0.50)):
        return

    # Dynamic programming over the lower second/millisecond fields. FGC rows
    # are sorted by finish time, so a large backward jump is treated as OCR
    # noise rather than a real result ordering.
    states: list[tuple[int, int, int, list[tuple[int, int]]]] = []
    first_candidates = candidates_by_row[0] if candidates_by_row else []
    for candidate_index, (value, weight) in enumerate(first_candidates):
        candidate_parts = parts(value)
        if candidate_parts is None:
            continue
        lower_ms = candidate_parts[1] * 1000 + candidate_parts[2]
        states.append((candidate_index, lower_ms, weight, [(0, candidate_index)]))

    for row_index in range(1, len(candidates_by_row)):
        candidates = candidates_by_row[row_index]
        parsed = []
        for candidate_index, (value, weight) in enumerate(candidates):
            candidate_parts = parts(value)
            if candidate_parts is None:
                continue
            lower_ms = candidate_parts[1] * 1000 + candidate_parts[2]
            parsed.append((candidate_index, lower_ms, weight))
        if not parsed or not states:
            continue

        next_states: dict[int, tuple[int, int, list[tuple[int, int]]]] = {}
        for candidate_index, current_ms, weight in parsed:
            best = None
            for _, previous_ms, previous_score, previous_path in states:
                # A finish time cannot move backwards by more than OCR noise.
                if current_ms + 50 < previous_ms:
                    continue
                score = previous_score + weight
                candidate = (score, current_ms, previous_path + [(row_index, candidate_index)])
                if best is None or candidate[0] > best[0]:
                    best = candidate
            if best is not None:
                next_states[candidate_index] = best

        if next_states:
            states = [
                (candidate_index, score, current_ms, path)
                for candidate_index, (score, current_ms, path) in next_states.items()
            ]

    chosen_by_row: dict[int, int] = {}
    if states:
        best_state = max(states, key=lambda state: state[1])
        for row_index, candidate_index in best_state[3]:
            chosen_by_row[row_index] = candidate_index

    prefix_text = f"{prefix[0]}:{prefix[1]:02d}:"
    for row_index, (row, candidates) in enumerate(zip(rows, candidates_by_row)):
        chosen_index = chosen_by_row.get(row_index)
        if chosen_index is not None and chosen_index < len(candidates):
            value = candidates[chosen_index][0]
            parsed = parts(value)
            if parsed is not None:
                row["time"] = f"{prefix_text}{parsed[1]:02d}.{parsed[2]:03d}"
                continue

        # Fallback: choose the strongest candidate and replace only its
        # hour/minute prefix.
        for value, _ in sorted(candidates, key=lambda item: item[1], reverse=True):
            parsed = parts(value)
            if parsed is not None:
                row["time"] = f"{prefix_text}{parsed[1]:02d}.{parsed[2]:03d}"
                break


def _read_gap_candidates(image: np.ndarray) -> list[str]:
    """Read FGC gap/delta text through several high-contrast OCR passes."""
    if image.size == 0:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    variants = [
        gray,
        cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY)[1],
        cv2.threshold(cv2.GaussianBlur(gray, (3, 3), 0), 170, 255, cv2.THRESH_BINARY)[1],
        cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 5
        ),
    ]
    values: list[str] = []
    for processed in variants:
        for psm in (7, 6):
            text = pytesseract.image_to_string(
                cv2.resize(processed, None, fx=7, fy=7, interpolation=cv2.INTER_CUBIC),
                config="--psm %d -c tessedit_char_whitelist=0123456789:,.+-Laps" % psm,
            ).strip()
            normalized = _normalize_gap(text)
            if normalized and normalized not in values:
                values.append(normalized)
    return values

def _derive_gaps_from_finish_times(rows: list[dict[str, str]]) -> None:
    """Derive FGC race gaps from final times when both values are available."""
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

    finished = [(index, to_ms(row.get("time", ""))) for index, row in enumerate(rows)]
    winner_ms = next((value for _, value in finished if value is not None), None)
    if winner_ms is None:
        return

    for index, value in finished:
        if value is None:
            continue
        gap_ms = max(0, value - winner_ms)
        seconds = gap_ms / 1000
        rows[index]["gap"] = f"+{seconds:.3f}"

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
    header_height = max(55, min(240, int((row_step or max(45, h // 30)) * 1.8)))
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
        "gap": ("gap", "delta"),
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
                    if key in found:
                        continue
                    if token in names or difflib.get_close_matches(token, names, n=1, cutoff=0.68):
                        found[key] = x
                        break

    required = ("pos", "name", "time", "gap") + (("grid",) if require_grid else ())
    if not all(key in found for key in required):
        return None

    bounds: dict[str, tuple[int, int]] = {}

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
    """Detect table boundaries from geometry, independent of separator color."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape

    gradient = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    magnitude = np.abs(gradient)
    threshold = max(18.0, float(np.percentile(magnitude, 92)))
    edges = (magnitude >= threshold).astype(np.uint8) * 255

    kernel_width = max(25, int(w * 0.20))
    horizontal = cv2.morphologyEx(
        edges,
        cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_width, 1)),
    )
    row_counts = np.count_nonzero(horizontal, axis=1)
    candidates = np.where(row_counts >= max(12, int(w * 0.15)))[0]

    groups: list[list[int]] = []
    for y in candidates:
        if not groups or y > groups[-1][-1] + 1:
            groups.append([int(y)])
        else:
            groups[-1].append(int(y))

    raw_lines = [int(round(sum(group) / len(group))) for group in groups if group]
    raw_lines = [y for y in raw_lines if y > h * 0.12]
    if len(raw_lines) < 3:
        return raw_lines

    merged: list[int] = []
    for y in raw_lines:
        if not merged or y - merged[-1] > 8:
            merged.append(y)
        else:
            merged[-1] = int(round((merged[-1] + y) / 2))

    if len(merged) < 3:
        return merged

    diffs = np.diff(merged)
    row_step = float(np.median(diffs[1:])) if len(diffs) >= 2 else float(np.median(diffs))
    if row_step > 0 and diffs[0] > row_step * 1.12:
        merged = merged[1:]

    return merged



def _select_table_boundaries(
    lines: list[int],
    expected_rows: int | None,
    image_height: int,
) -> list[int]:
    """Select the actual result-table boundaries from detected horizontal lines."""
    if not lines:
        return []
    if not expected_rows or expected_rows < 1:
        return lines

    target = expected_rows + 1
    if len(lines) == target:
        return lines

    if len(lines) > target:
        best_window = None
        best_score = float("inf")
        for start in range(0, len(lines) - target + 1):
            window = lines[start:start + target]
            diffs = np.diff(window)
            if len(diffs) == 0 or np.any(diffs <= 0):
                continue
            median = float(np.median(diffs))
            if median <= 0:
                continue
            # Prefer a regular row cadence. This naturally excludes a larger
            # header/border gap before the real first result row.
            deviation = float(np.mean(np.abs(diffs - median)))
            relative = deviation / median
            score = relative + (0.001 * start)
            if score < best_score:
                best_score = score
                best_window = window
        if best_window is not None:
            return best_window

    # If the bottom separator is not detected, add exactly one boundary.
    if len(lines) == expected_rows:
        step = int(np.median(np.diff(lines))) if len(lines) > 1 else max(45, image_height // 30)
        final_boundary = min(image_height - 5, lines[-1] + step)
        if final_boundary > lines[-1]:
            return lines + [final_boundary]

    return lines[:target]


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
    expected_rows = len([d for d in (known_drivers or []) if str(d).strip()])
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
    finished_position = 0
    row_warnings: list[str] = []
    time_candidates_by_row: list[list[tuple[str, int]]] = []

    for index in range(len(boundaries) - 1):
        y1 = boundaries[index] + 2
        y2 = boundaries[index + 1] - 2
        if y2 - y1 < 20:
            continue

        number_crop = image[y1:y2, columns["driver_number"][0]:columns["driver_number"][1]] if "driver_number" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        name_crop = image[y1:y2, columns["name"][0]:columns["name"][1]]
        team_crop = image[y1:y2, columns["team"][0]:columns["team"][1]] if "team" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        grid_crop = image[y1:y2, columns["grid"][0]:columns["grid"][1]] if "grid" in columns else np.empty((0, 0, 3), dtype=np.uint8)
        time_crop = image[y1:y2, columns["time"][0]:columns["time"][1]]
        gap_crop = image[y1:y2, columns["gap"][0]:columns["gap"][1]]

        driver_number = _ocr(number_crop, psm=10, whitelist="0123456789", scale=4) if number_crop.size else ""
        if not re.fullmatch(r"\d{1,3}", driver_number):
            driver_number = ""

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
        raw_gap = gap_candidates[0] if gap_candidates else ""

        # Row-level fallback: if a narrow column crop misses text because of
        # anti-aliasing/italic rendering, OCR the complete row and recover the
        # known team/time from the same visual row. This is a fallback only.
        if (not raw_time or not raw_gap or not team) and known_teams:
            full_row = _ocr(image[y1:y2, :], psm=6, scale=4)
            if not team:
                team = _canonicalize(full_row, known_teams, threshold=0.72)
            if not raw_time:
                time_match = re.search(r"\b\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\b", full_row)
                if time_match:
                    raw_time = time_match.group(0)
            if not raw_gap:
                gap_match = re.search(r"\+\s*\d+[.,]\d{3}(?:\s*Laps?)?", full_row, re.I)
                if gap_match:
                    raw_gap = gap_match.group(0)

        # FGC displays the leader's delta as a placeholder rather than a
        # numeric value. Normalize that to zero so the Gap column is never blank.
        if not raw_gap and finished_position == 0:
            raw_gap = "+0.000"
        elif finished_position == 0 and re.search(r"\+\s*[-_:]+", raw_gap):
            raw_gap = "+0.000"

        is_dnf = bool(re.search(r"\bDNF\b|Laps", raw_time, re.I) or re.search(r"\bDNF\b", raw_gap, re.I))
        if is_dnf:
            status = "DNF"
            pos = "DNF"
            time = _normalize_gap(raw_time)
            gap = _normalize_gap(raw_gap)
        else:
            finished_position += 1
            status = "FINISHED"
            pos = str(finished_position)
            time = _normalize_time(raw_time)
            gap = _normalize_gap(raw_gap)

        tyre_range = columns.get("stops")
        if tyre_range:
            # Stops is the tyre-marker column in FGC. Include the full marker
            # gutter rather than relying on a theme/color-specific coordinate.
            tyre_range = (max(0, tyre_range[0] - 20), min(w, tyre_range[1]))
        elif "gap" in columns:
            # Header OCR can miss "Stops"; the marker column is still the
            # rightmost table column after Gap.
            tyre_range = (min(w, columns["gap"][1] + 12), w)
        tyres = ", ".join(_classify_tyres(image, y1, y2, tyre_range)) if session_type in {"RACE", "SPRINT"} else ""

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
        if session_type in {"RACE", "SPRINT"} and not tyres:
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
        _derive_gaps_from_finish_times(rows)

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
