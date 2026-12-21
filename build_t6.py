#!/usr/bin/env python3
"""Generate data-t6.js (Term VI) for the MDI PGDM personal timetable site.

Reads:
  - termvielectiveslistsectionwisetimetable/T6, PGDM, 2025-27.doc
    (converted to .docx with LibreOffice, because macOS textutil drops the grid table)
  - one .xlsx per course in the same folder; each section is its own sheet
    (A, B, ...), single-section courses use a "LIST"/"list"/course-named sheet,
    and the "EMAIL" sheets are ignored.

Writes data-t6.js with a global `TT_DATA_T6` object, same shape as data-t5.js.
"""
import docx, openpyxl, glob, os, re, json, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(HERE, "termvielectiveslistsectionwisetimetable")
DOC = os.path.join(SRC_DIR, "T6, PGDM, 2025-27.doc")
OUT = os.path.join(HERE, "data-t6.js")

SLOTS = [
    "8:30-10:00 AM", "10:15-11:45 AM", "12:00-1:30 PM",
    "2:15-3:45 PM", "4:00-5:30 PM", "5:45-7:15 PM", "7:30-9:00 PM",
]
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
        "Saturday", "Sunday"]

# Known typos in the official grid: (day, slot index, course, printed section) -> real section.
# (Fixed in the revised doc; kept as a no-op safeguard.)
# Thursday slot II used to say "GAI (B)", but GAI (B) is already in slot III that day and
# Tuesday has GAI (A) in slot II / GAI (B) in slot III, so slot II is section A.
GRID_FIXES = {("Thursday", 1, "GAI", "B"): "A"}

# ---- 0. .doc -> .docx -------------------------------------------------------
tmp = tempfile.mkdtemp()
shutil.copy(DOC, os.path.join(tmp, "t6.doc"))
subprocess.run(
    ["soffice", "--headless", f"-env:UserInstallation=file://{tmp}/profile",
     "--convert-to", "docx", "--outdir", tmp, os.path.join(tmp, "t6.doc")],
    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
d = docx.Document(os.path.join(tmp, "t6.docx"))
grid_table, elective_table = d.tables[0], d.tables[1]

# ---- 1. Course metadata -----------------------------------------------------
hdr = [x.text.strip().lower() for x in elective_table.rows[0].cells]
def colidx(*needles):
    for i, h in enumerate(hdr):
        if any(n in h for n in needles):
            return i
    return -1
CI_NAME, CI_ABBR, CI_FAC = colidx("subject"), colidx("abb."), colidx("prof")

COURSE_NAME, COURSE_FACULTY = {}, {}
for row in elective_table.rows[1:]:
    c = [x.text.strip() for x in row.cells]
    abbr = c[CI_ABBR]
    if not abbr:
        continue
    COURSE_NAME[abbr] = re.sub(r"\s+", " ", c[CI_NAME]).strip()
    fac = re.sub(r"\s*\(Visiting Faculty\)", "", c[CI_FAC])
    COURSE_FACULTY[abbr] = [f.strip() for f in fac.split("/") if f.strip()]

ABBRS = sorted(COURSE_NAME, key=len, reverse=True)  # longest first

# ---- 2. Weekly grid ---------------------------------------------------------
def find_abbr(text, i):
    if i > 0 and (text[i-1].isalnum() or text[i-1] == "&"):
        return None
    for a in ABBRS:
        j = i + len(a)
        if text.startswith(a, i) and not (j < len(text) and text[j].isalnum()):
            return a
    return None

def parse_cell(text):
    marks, i = [], 0
    while i < len(text):
        a = find_abbr(text, i)
        if a:
            marks.append((i, a)); i += len(a)
        else:
            i += 1
    entries = []
    for k, (pos, abbr) in enumerate(marks):
        end = marks[k+1][0] if k+1 < len(marks) else len(text)
        rest = text[pos+len(abbr):end]
        sec = None
        m = re.search(r"\(\s*([A-F])\s*\)", rest)
        if m:
            sec = m.group(1)
            rest = rest[:m.start()] + " " + rest[m.end():]
        # pull out the room (G-12, N-1, L-B, CC Lab), same "ROOM (FAC)" shape as Term V
        room = ""
        m = re.search(r"\b(?:CC\s*Lab|[GN]-\d+|L-B)\b", rest, re.I)
        if m:
            room = re.sub(r"\s+", " ", m.group(0)).strip()
            if room.upper().startswith("CC"):
                room = "CC Lab"
            rest = rest[:m.start()] + " " + rest[m.end():]
        rest = re.sub(r"\bCC\b", " ", rest)  # stray marker
        fac = re.sub(r"[()\s]+", " ", rest).strip()
        details = " ".join(x for x in (room, f"({fac})" if fac else "") if x)
        entries.append({"course": abbr, "section": sec, "details": details})
    return entries

meetings = {}
seen = set()
for row in grid_table.rows[1:]:
    day = row.cells[0].text.strip()
    if day not in DAYS:
        continue
    for ci in range(1, min(len(SLOTS) + 1, len(row.cells))):
        for e in parse_cell(row.cells[ci].text):
            sec = GRID_FIXES.get((day, ci-1, e["course"], e["section"]), e["section"])
            key = (e["course"], sec, day, ci-1)
            if key in seen:  # merged cells repeat text
                continue
            seen.add(key)
            meetings.setdefault(e["course"], {}).setdefault(sec or "", []).append(
                {"day": day, "slot": ci-1, "details": e["details"]})

missing = set(COURSE_NAME) - set(meetings)
if missing:
    print("WARN: courses with no slot in the grid:", sorted(missing), file=sys.stderr)

# ---- 3. Student lists -------------------------------------------------------
students = {}
email_only = []  # (course, roll, name) rows from EMAIL sheets of unsectioned courses
for f in sorted(glob.glob(os.path.join(SRC_DIR, "*.xlsx"))):
    abbr = os.path.splitext(os.path.basename(f))[0]
    if abbr not in meetings:
        print(f"WARN: {abbr}.xlsx has no course in the grid", file=sys.stderr)
        continue
    sectioned = set(meetings[abbr]) - {""}
    wb = openpyxl.load_workbook(f, data_only=True)
    # The course list sheets are the source of truth. The EMAIL sheet is sometimes
    # out of step: it can miss a student the list has a duplicate row for (SOM) or
    # still hold students who switched to another course (RAI -> FACD). Students who
    # are only on the EMAIL sheet are collected and decided on after all lists load.
    for ws in wb.worksheets:
        title = ws.title.strip()
        if title.lower().startswith("email"):
            if not sectioned:
                for r in ws.iter_rows(min_row=2, values_only=True):
                    if r and len(r) > 2 and r[1] and r[2]:
                        email_only.append((abbr, str(r[1]).strip().upper(),
                                           re.sub(r"\s+", " ", str(r[2])).strip()))
            continue
        sec = title.upper() if title.upper() in sectioned else None
        if sectioned and sec is None:
            print(f"WARN: {abbr} sheet '{title}' doesn't match a section", file=sys.stderr)
        for r in ws.iter_rows(min_row=2, values_only=True):
            if not r or len(r) < 3 or not r[1] or not r[2]:
                continue
            roll, name = str(r[1]).strip().upper(), re.sub(r"\s+", " ", str(r[2])).strip()
            if not re.match(r"^\d{2}P\d+$", roll):
                continue
            st = students.setdefault(roll, {"name": name, "courses": []})
            if not any(c["course"] == abbr for c in st["courses"]):
                st["courses"].append({"course": abbr, "section": sec})

def slots_of(course, section):
    return {(m["day"], m["slot"]) for m in meetings[course].get(section or "", [])}

for abbr, roll, name in email_only:
    if not re.match(r"^\d{2}P\d+$", roll):
        continue
    st = students.get(roll)
    if st and any(c["course"] == abbr for c in st["courses"]):
        continue
    taken = set().union(*(slots_of(c["course"], c["section"]) for c in st["courses"])) if st else set()
    clash = taken & slots_of(abbr, None)
    if clash:
        print(f"SKIP: {roll} is only on the {abbr} email sheet and {abbr} clashes with "
              f"their other courses (likely switched out) - not added", file=sys.stderr)
        continue
    print(f"ADD:  {roll} is only on the {abbr} email sheet - added", file=sys.stderr)
    st = students.setdefault(roll, {"name": name, "courses": []})
    st["courses"].append({"course": abbr, "section": None})

# Manual additions: students added to a course who aren't on its official list.
MANUAL_ADDS = [
    ("25P145", "CRID", None),  # Hemang Agarwal
    ("25P205", "NS", "C"),     # Devansh Varshney
]
for roll, abbr, sec in MANUAL_ADDS:
    st = students[roll]
    if not any(c["course"] == abbr for c in st["courses"]):
        st["courses"].append({"course": abbr, "section": sec})
        st["courses"].sort(key=lambda c: c["course"])

# Manual drops / section switches: (roll, course, new section or None to drop the course).
MANUAL_CHANGES = [
    ("25P285", "HS", None),   # Saksham Garg dropped HS
    ("25P285", "DDM", "A"),   # Saksham Garg moved DDM B -> A
    ("25P357", "ACS", "C"),   # Siddharth Porwal moved ACS B -> C
    ("25P340", "NS", "B"),    # Paridhi Porwal: NS A -> B
    ("25P340", "ACS", "C"),   # Paridhi Porwal: ACS B -> C
    ("25P340", "MTPP", "C"),  # Paridhi Porwal: MTPP A -> C
    ("25P340", "SAJV", "B"),  # Paridhi Porwal: SAJV A -> B
]
for roll, abbr, sec in MANUAL_CHANGES:
    st = students[roll]
    st["courses"] = [c for c in st["courses"] if c["course"] != abbr]
    if sec:
        st["courses"].append({"course": abbr, "section": sec})
        st["courses"].sort(key=lambda c: c["course"])

students = dict(sorted(students.items()))

# ---- 4. Emit ----------------------------------------------------------------
data = {
    "slots": SLOTS,
    "days": DAYS,
    "courses": {a: {"name": COURSE_NAME.get(a, a), "faculty": COURSE_FACULTY.get(a, [])}
                for a in meetings},
    "meetings": meetings,
    "students": students,
}
with open(OUT, "w") as fh:
    fh.write("window.TT_DATA_T6 = ")
    json.dump(data, fh, ensure_ascii=False, indent=1)
    fh.write(";\n")
shutil.rmtree(tmp, ignore_errors=True)

print(f"Wrote {OUT}")
print(f"  courses: {len(meetings)}  students: {len(students)}  "
      f"enrollments: {sum(len(s['courses']) for s in students.values())}")
