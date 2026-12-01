import io

p = "radar.py"
s = io.open(p, encoding="utf-8", newline="").read()
nl = "\r\n" if "\r\n" in s else "\n"
L = lambda *rows: nl.join(rows)

# 1) drop --compressed (it reproduces the FRED stall)
s = s.replace('    cmd = [exe, "-sS", "--max-time", str(timeout), "-A", "Mozilla/5.0",\n           "--compressed"]\n',
              '    cmd = [exe, "-sS", "--max-time", str(timeout), "-A", "Mozilla/5.0"]\n')
s = s.replace('    cmd = [exe, "-sS", "--max-time", str(timeout), "-A", "Mozilla/5.0",' + nl + '           "--compressed"]' + nl,
              '    cmd = [exe, "-sS", "--max-time", str(timeout), "-A", "Mozilla/5.0"]' + nl)

# 2) tag every series with its provenance
s = s.replace('def _series_from_pairs(pairs):', 'def _series_from_pairs(pairs, src="treasury"):', 1)
s = s.replace('    return {\n        "asof": pairs[-1][0],', '    return {\n        "src": src,\n        "asof": pairs[-1][0],', 1)
s = s.replace('    return {' + nl + '        "asof": pairs[-1][0],',
              '    return {' + nl + '        "src": src,' + nl + '        "asof": pairs[-1][0],', 1)
s = s.replace('        out[h] = {\n            "asof": series[-1][0],', '        out[h] = {\n            "src": "fred",\n            "asof": series[-1][0],', 1)
s = s.replace('        out[h] = {' + nl + '            "asof": series[-1][0],',
              '        out[h] = {' + nl + '            "src": "fred",' + nl + '            "asof": series[-1][0],', 1)

# 3) cache layer
cache_fn = L(
    "",
    "# --------------------------------------------------------------- cache",
    "CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), \"cache\")",
    "CACHE_FILE = os.path.join(CACHE_DIR, \"fred.json\")",
    "",
    "",
    "def _cache_load():",
    "    try:",
    "        with open(CACHE_FILE, encoding=\"utf-8\") as f:",
    "            return json.load(f)",
    "    except Exception:  # noqa: BLE001",
    "        return {}",
    "",
    "",
    "def _cache_save(fred):",
    '    """Persist the last good values so a blocked/down source degrades to stale,',
    '    not to a hole in the report."""',
    "    try:",
    "        os.makedirs(CACHE_DIR, exist_ok=True)",
    "        merged = _cache_load()",
    "        for k, v in fred.items():",
    "            if v.get(\"src\") == \"fred\":",
    "                merged[k] = v",
    "        with open(CACHE_FILE, \"w\", encoding=\"utf-8\") as f:",
    "            json.dump(merged, f, ensure_ascii=False, indent=1)",
    "    except Exception as e:  # noqa: BLE001",
    "        ERRORS.append(f\"cache write: {type(e).__name__}\")",
    "",
    "",
    "def _cache_fill(fred):",
    "    cached = _cache_load()",
    "    used = []",
    "    for k, v in cached.items():",
    "        if k not in fred and isinstance(v, dict) and v.get(\"last\") is not None:",
    "            item = dict(v)",
    "            item[\"src\"] = \"cache\"",
    "            fred[k] = item",
    "            used.append(f\"{k}({v.get('asof')})\")",
    "    if used:",
    "        ERRORS.append(\"cache filled: \" + \", \".join(used[:6]))",
    "    return fred",
    "",
)
s = s.replace("# -------------------------------------------------------------- calendar",
              cache_fn + nl + "# -------------------------------------------------------------- calendar", 1)

# 4) call cache save/fill at the end of load_fred (right before its return out)
marker = "    return out" + nl + nl + nl + "# ------------------------------------------------- treasury"
assert marker in s, "load_fred tail not found"
s = s.replace(marker, "    _cache_save(out)" + nl + "    return _cache_fill(out)" + nl + nl + nl
              + "# ------------------------------------------------- treasury", 1)

# main(): also persist snapshot cache after the run
s = s.replace('    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshot.json")',
              '    _cache_save(fr)\n    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "snapshot.json")', 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)
print("radar.py: provenance + cache layer")

# 5) report.py: mark cached values
p2 = "report.py"
r = io.open(p2, encoding="utf-8", newline="").read()
r = r.replace("""        A(f"| {name} | {fmt(v['last'], 3 if abs(v['last'] or 0) < 100 else 0)} | {v['asof']} | \"""",
              """        stale = " ⚠️缓存" if v.get("src") == "cache" else ""
        A(f"| {name} | {fmt(v['last'], 3 if abs(v['last'] or 0) < 100 else 0)}{stale} | {v['asof']} | \"""")
io.open(p2, "w", encoding="utf-8", newline="").write(r)
print("report.py: cache marker")
print("verify:", "stale" in r)