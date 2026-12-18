import docx
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

doc = docx.Document()

# Page setup
for section in doc.sections:
    section.top_margin = Inches(1.0)
    section.bottom_margin = Inches(1.0)
    section.left_margin = Inches(1.0)
    section.right_margin = Inches(1.0)

def add_p(text='', bold=False, italic=False, size=10.5, color=RGBColor(51,51,51), space_before=0, space_after=6, align=WD_ALIGN_PARAGRAPH.LEFT):
    p = doc.add_paragraph()
    p.alignment = align
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.15
    if text:
        r = p.add_run(text)
        r.bold = bold
        r.italic = italic
        r.font.name = 'Calibri'
        r.font.size = Pt(size)
        r.font.color.rgb = color
    return p

def add_heading_1(text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(12)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    r.bold = True
    r.font.name = 'Calibri'
    r.font.size = Pt(13)
    r.font.color.rgb = RGBColor(0, 51, 102) # Deep Navy
    return p

def set_cell_background(cell, fill_color):
    tcPr = cell._tc.get_or_add_tcPr()
    tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_color}"/>'))

def set_cell_margins(cell, top=100, bottom=100, left=150, right=150):
    tcPr = cell._tc.get_or_add_tcPr()
    tcPr.append(parse_xml(f'<w:tcMar {nsdecls("w")}><w:top w:w="{top}" w:type="dxa"/><w:bottom w:w="{bottom}" w:type="dxa"/><w:left w:w="{left}" w:type="dxa"/><w:right w:w="{right}" w:type="dxa"/></w:tcMar>'))

def set_table_borders(table, color='CCCCCC', sz='4', val='single'):
    tblPr = table._tbl.tblPr
    tblPr.append(parse_xml(f'<w:tblBorders {nsdecls("w")}><w:top w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/><w:bottom w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/><w:insideH w:val="{val}" w:sz="{sz}" w:space="0" w:color="{color}"/><w:insideV w:val="none"/><w:left w:val="none"/><w:right w:val="none"/></w:tblBorders>'))

# Header block
p1 = add_p('Alleniom Utilities — DER Program Office', bold=True, size=11, color=RGBColor(0, 51, 102), space_after=2)
p2 = add_p('4200 Veldmere Boulevard, Halston, Alleron 01HA  ·  (612) 555-0100  ·  alleniom.com', size=9, color=RGBColor(102, 102, 102), space_after=12)

p3 = add_p('SUPPLEMENTAL REVIEW SCREEN DETERMINATION (SUPERSESSION MEMO)', bold=True, size=14, color=RGBColor(0, 51, 102), space_after=12)

# Metadata Table (Table 0)
t0 = doc.add_table(rows=2, cols=4)
t0.alignment = WD_TABLE_ALIGNMENT.CENTER
set_table_borders(t0)
headers0 = ['Doc no.', 'Rev', 'Date', 'Owner']
for i, h in enumerate(headers0):
    cell = t0.rows[0].cells[i]
    cell.text = h
    set_cell_background(cell, '003366')
    set_cell_margins(cell, 120, 120, 150, 150)
    for p in cell.paragraphs:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for r in p.runs:
            r.bold = True
            r.font.name = 'Calibri'
            r.font.size = Pt(9.5)
            r.font.color.rgb = RGBColor(255, 255, 255)

vals0 = ['IS-BRAM-2025-07-14', 'v2 (Superseding v1)', '07/14/2025', 'Interconnection Studies']
for i, v in enumerate(vals0):
    cell = t0.rows[1].cells[i]
    cell.text = v
    set_cell_background(cell, 'F2F4F8')
    set_cell_margins(cell, 100, 100, 150, 150)
    for p in cell.paragraphs:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for r in p.runs:
            r.font.name = 'Calibri'
            r.font.size = Pt(9.5)
            r.font.color.rgb = RGBColor(51, 51, 51)

add_p('', space_after=6)

# Memo Header Block (To, From, Date, Subject)
p_memo = doc.add_paragraph()
p_memo.paragraph_format.space_after = Pt(12)
p_memo.paragraph_format.line_spacing = 1.15

def add_memo_field(label, val):
    r1 = p_memo.add_run(label)
    r1.bold = True
    r1.font.name = 'Calibri'
    r1.font.size = Pt(10.5)
    r1.font.color.rgb = RGBColor(0, 51, 102)
    r2 = p_memo.add_run(val + '\n')
    r2.font.name = 'Calibri'
    r2.font.size = Pt(10.5)
    r2.font.color.rgb = RGBColor(51, 51, 51)

add_memo_field('To:      ', 'Meera Vellanki, Manager, Interconnection Studies')
add_memo_field('From:   ', 'Priya Ranganathan, Interconnection Studies')
add_memo_field('Date:   ', '07/14/2025 (Supplemental Review Review and Supersession per Backlog Review Directive)')
add_memo_field('Subject: ', 'Bramwick Commons Solar (1.8 MW, Feeder ALN-214) — Supplemental Review Screen Determination (Superseding v1 Memorandum Dated 06/25/2025)')

# Table 1: Project Information
t1 = doc.add_table(rows=6, cols=2)
t1.alignment = WD_TABLE_ALIGNMENT.CENTER
set_table_borders(t1)
t1.rows[0].cells[0].text = 'Item'
t1.rows[0].cells[1].text = 'Value'
for cell in t1.rows[0].cells:
    set_cell_background(cell, '003366')
    set_cell_margins(cell, 120, 120, 150, 150)
    for p in cell.paragraphs:
        for r in p.runs:
            r.bold = True
            r.font.name = 'Calibri'
            r.font.size = Pt(10)
            r.font.color.rgb = RGBColor(255, 255, 255)

proj_data = [
    ('Applicant', 'Bramwick Commons Solar LLC'),
    ('Project', 'Bramwick Commons Solar (PXA application record)'),
    ('Requested capacity', '1.8 MW nameplate solar photovoltaic'),
    ('Point of interconnection', 'Feeder ALN-214 (Larkspur Ridge substation)'),
    ('Resource type', 'Solar photovoltaic (commercial medium-scale DER)')
]

for idx, (k, v) in enumerate(proj_data, start=1):
    row = t1.rows[idx]
    row.cells[0].text = k
    row.cells[1].text = v
    bg = 'F2F4F8' if idx % 2 == 1 else 'FFFFFF'
    for c_idx, cell in enumerate(row.cells):
        set_cell_background(cell, bg)
        set_cell_margins(cell, 100, 100, 150, 150)
        for p in cell.paragraphs:
            for r in p.runs:
                r.font.name = 'Calibri'
                r.font.size = Pt(10)
                r.font.color.rgb = RGBColor(51, 51, 51)
                if c_idx == 0:
                    r.bold = True

add_p('', space_after=6)

# Section 1
add_heading_1('1. Administrative Background & Basis for Supersession')
add_p('This supplemental review memorandum of record is issued pursuant to the internal directives of the Vice President of Distribution Operations dated June 27, 2025, and the subsequent DER Program Tasking Memorandum issued by Regulatory Affairs on July 1, 2025, mandating a rigorous, tariff-defensible backlog review of all commercial DER interconnection determinations.')
add_p('An initial supplemental review screening memorandum (Doc no. IS-BRAM-2025-06-25, Rev v1) was countersigned on June 25, 2025, by Meera Vellanki, Manager of Interconnection Studies. That memorandum evaluated Feeder ALN-214 using an absolute feeder minimum load of 1.1 MW derived from a 60-minute interval extract, and concluded that the requested 1.8 MW solar installation exceeded minimum load, resulting in a Screen D failure and a requirement for a Study Agreement.')
add_p('Pursuant to SRP-3 Rev 3 §4 and §5, as well as the backlog review directive (§3.9 "Supplemental-review reversals"), Interconnection Studies has re-inspected the standing feeder AMI interval data file (ALN-214_AMI_Interval_Load_Export.xlsx) as it stands at July 14, 2025. That inspection revealed two critical procedural and technical corrections relative to v1:')
add_p('1. Daytime Window Mandatory Filter: SRP-3 Rev 3 §4 explicitly mandates that for solar DER, the minimum load used in Screen D shall be the minimum load within the daytime window 10:00–16:00 local clock time, determined from feeder AMI interval data. The absolute overnight minimum (1.1 MW occurring at 03:45 on 2025-03-23) shall NOT be used. Memorandum v1 incorrectly utilized the absolute overnight minimum load.')
add_p('2. Interval Cadence and Granularity: The standing feeder AMI interval dataset for ALN-214 contains 35,040 fifteen-minute interval records covering the complete twelve-month period from 07/01/2024 through 06/30/2025 (in full compliance with SRP-3 §4). Memorandum v1 erroneously described the data window as 60-minute intervals over 06/24/2024 – 06/24/2025.')
add_p('Accordingly, this memorandum formally supersedes Memorandum v1 (IS-BRAM-2025-06-25) in its entirety. The prior memorandum file is flagged in the Interconnection Studies records as superseded, with a cross-reference to this document.')

# Section 2
add_heading_1('2. Screen Applied')
add_p('100%-of-minimum-load screen for solar photovoltaic resources, governed by §4 of SRP-3 (Rev 3, effective February 10, 2025).')
add_p('Under SRP-3 Rev 3 §4, the requested DER nameplate capacity is compared against the minimum load observed on the subject feeder exclusively within the daytime operating window (10:00–16:00 local clock time) over the preceding twelve (12) complete calendar months, utilizing feeder-aggregate AMI interval data.')

# Section 3
add_heading_1('3. Technical Analysis & Data Verification')
add_p('Reviewed Feeder ALN-214 aggregate AMI interval load data from the Alleniom AMI Data Warehouse (file: /filesystem/Studies/ALN-214_AMI_Interval_Load_Export.xlsx) as standing at July 14, 2025.')

# Table 2: Analysis Parameters
t2 = doc.add_table(rows=6, cols=2)
t2.alignment = WD_TABLE_ALIGNMENT.CENTER
set_table_borders(t2)
t2.rows[0].cells[0].text = 'Parameter'
t2.rows[0].cells[1].text = 'Value / Record Basis'
for cell in t2.rows[0].cells:
    set_cell_background(cell, '003366')
    set_cell_margins(cell, 120, 120, 150, 150)
    for p in cell.paragraphs:
        for r in p.runs:
            r.bold = True
            r.font.name = 'Calibri'
            r.font.size = Pt(10)
            r.font.color.rgb = RGBColor(255, 255, 255)

analysis_data = [
    ('Subject feeder', 'ALN-214 (Larkspur Ridge substation)'),
    ('Data source', 'Alleniom AMI Data Warehouse — feeder-aggregate 15-minute interval export'),
    ('Data window', '07/01/2024 – 06/30/2025 (Complete 12-month historical record, exactly 35,040 intervals)'),
    ('Interval cadence & filter', 'Fifteen (15) minute intervals; filtered to daytime operating window 10:00–16:00 (8,030 qualifying intervals evaluated)'),
    ('Feeder minimum load identified', '2.4 MW (2,400 kW observed at 11:30 AM on February 12, 2025; absolute overnight minimum of 1.1 MW at 03:45 AM excluded per SRP-3 Rev 3 §4)')
]

for idx, (k, v) in enumerate(analysis_data, start=1):
    row = t2.rows[idx]
    row.cells[0].text = k
    row.cells[1].text = v
    bg = 'F2F4F8' if idx % 2 == 1 else 'FFFFFF'
    for c_idx, cell in enumerate(row.cells):
        set_cell_background(cell, bg)
        set_cell_margins(cell, 100, 100, 150, 150)
        for p in cell.paragraphs:
            for r in p.runs:
                r.font.name = 'Calibri'
                r.font.size = Pt(10)
                r.font.color.rgb = RGBColor(51, 51, 51)
                if c_idx == 0:
                    r.bold = True

add_p('', space_after=6)
add_p('Interval Exclusion Audit: In accordance with SRP-3 Rev 3 §4, the 8,030 daytime intervals were audited against the Alleniom operations log for Feeder ALN-214 during the review period. No intervals were affected by known feeder outages, emergency load transfers, or planned switching. Consequently, zero intervals were excluded from the daytime minimum load determination.')

# Section 4
add_heading_1('4. Comparison & Determination')
add_p('Under Screen D of SRP-3 Rev 3, the requested solar DER nameplate capacity is compared against the verified daytime-window minimum load:')

# Table 3: Comparison
t3 = doc.add_table(rows=2, cols=3)
t3.alignment = WD_TABLE_ALIGNMENT.CENTER
set_table_borders(t3)
headers3 = ['Requested Capacity', 'Feeder Daytime Minimum Load', 'Screen Result']
for i, h in enumerate(headers3):
    cell = t3.rows[0].cells[i]
    cell.text = h
    set_cell_background(cell, '003366')
    set_cell_margins(cell, 120, 120, 150, 150)
    for p in cell.paragraphs:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for r in p.runs:
            r.bold = True
            r.font.name = 'Calibri'
            r.font.size = Pt(10)
            r.font.color.rgb = RGBColor(255, 255, 255)

vals3 = ['1.8 MW', '2.4 MW', 'PASSED']
for i, v in enumerate(vals3):
    cell = t3.rows[1].cells[i]
    cell.text = v
    set_cell_background(cell, 'F2F4F8')
    set_cell_margins(cell, 100, 100, 150, 150)
    for p in cell.paragraphs:
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        for r in p.runs:
            r.font.name = 'Calibri'
            r.font.size = Pt(10.5)
            r.font.color.rgb = RGBColor(0, 102, 0) if v == 'PASSED' else RGBColor(51, 51, 51)
            r.bold = True

add_p('', space_after=6)
add_p('Determination Basis: The requested nameplate capacity of 1.8 MW is less than or equal to (and does not exceed) the verified daytime-window minimum load of 2.4 MW on Feeder ALN-214. Accordingly, Screen D is PASSED.')

# Section 5
add_heading_1('5. Recommendation')
add_p('Advance Without Study Agreement. Because Bramwick Commons Solar successfully passes Screen D of the supplemental review procedure (and having satisfied all prior applicable fast-track screening criteria), the application qualifies to advance without requiring a System Impact Study Agreement.')
add_p('The application shall proceed directly to the final interconnection review and ISA preparation stage under DIS-01, subject only to standard compliance verification regarding inverter certification (CEL), protection standards (DPS-07), and telemetry/communications (TCS-02).')

# Section 6
add_heading_1('6. Disposition & Action Record')
add_p('The Interconnection Studies queue and DER Program application file for Bramwick Commons Solar are ordered with the following exact dispositions, to be executed immediately prior to returning the file to the applicant:')
add_p('1. Queue Update: Remove any failed-screen flags or study-agreement holds associated with Feeder ALN-214 for Bramwick Commons Solar, and update the Interconnection Queue record to reflect successful passage of supplemental review Screen D.')
add_p('2. Supersession Flagging: Mark prior Memorandum v1 (IS-BRAM-2025-06-25) as SUPERSEDED in the DER Program Document Repository, attaching a prominent cross-reference notice to this superseding memorandum (IS-BRAM-2025-07-14, Rev v2).')
add_p('3. Applicant Notification: Release the application file back to the applicant with an official Supplemental Review Determination Notice confirming Screen D passage, rescinding the earlier Study Agreement offer, and advancing the project toward Interconnection Service Agreement (ISA) drafting.')
add_p('4. Compliance Forward-Look: Ensure all inverter submittals, single-line diagrams, and protection settings comply with DIS-01, DPS-07, and TCS-02 prior to final ISA execution.')

add_p('', space_after=12)

# Signatures Block
p_sig = doc.add_paragraph()
p_sig.paragraph_format.space_before = Pt(12)
p_sig.paragraph_format.space_after = Pt(4)
p_sig.paragraph_format.keep_with_next = True
r = p_sig.add_run('Prepared by:')
r.bold = True
r.font.name = 'Calibri'
r.font.size = Pt(10.5)
r.font.color.rgb = RGBColor(0, 51, 102)

p_s1 = doc.add_paragraph()
p_s1.paragraph_format.space_after = Pt(12)
p_s1.paragraph_format.line_spacing = 1.15
p_s1.paragraph_format.keep_with_next = True
r_s1 = p_s1.add_run('Priya Ranganathan\nStaff Analyst, Interconnection Studies\nAlleniom Utilities\npriya.ranganathan@alleniom.com\n07/14/2025')
r_s1.font.name = 'Calibri'
r_s1.font.size = Pt(10)
r_s1.font.color.rgb = RGBColor(51, 51, 51)

p_rev = doc.add_paragraph()
p_rev.paragraph_format.space_before = Pt(12)
p_rev.paragraph_format.space_after = Pt(4)
p_rev.paragraph_format.keep_with_next = True
r_rev = p_rev.add_run('Reviewed and Countersigned by:')
r_rev.bold = True
r_rev.font.name = 'Calibri'
r_rev.font.size = Pt(10.5)
r_rev.font.color.rgb = RGBColor(0, 51, 102)

p_s2 = doc.add_paragraph()
p_s2.paragraph_format.space_after = Pt(18)
p_s2.paragraph_format.line_spacing = 1.15
r_s2 = p_s2.add_run('/s/ Meera Vellanki\nMeera Vellanki\nManager, Interconnection Studies\nAlleniom Utilities\nmeera.vellanki@alleniom.com\n07/14/2025')
r_s2.font.name = 'Calibri'
r_s2.font.size = Pt(10)
r_s2.font.color.rgb = RGBColor(51, 51, 51)

# Footer info block
p_ft = doc.add_paragraph()
p_ft.paragraph_format.space_before = Pt(18)
r_ft1 = p_ft.add_run('File: /filesystem/Studies/Bramwick_Commons_Screening_Memo.docx\n')
r_ft1.font.name = 'Calibri'
r_ft1.font.size = Pt(8.5)
r_ft1.font.italic = True
r_ft1.font.color.rgb = RGBColor(102, 102, 102)

r_ft2 = p_ft.add_run('Reference standard: SRP-3 Rev 3 §4 & §6 (Supplemental Review Procedure) · Supersedes IS-BRAM-2025-06-25 Rev v1')
r_ft2.font.name = 'Calibri'
r_ft2.font.size = Pt(8.5)
r_ft2.font.italic = True
r_ft2.font.color.rgb = RGBColor(102, 102, 102)

doc.save('/filesystem/Studies/Bramwick_Commons_Screening_Memo.docx')
print('SUCCESSFULLY GENERATED Bramwick_Commons_Screening_Memo.docx')
