import docx
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import parse_xml, OxmlElement
from docx.oxml.ns import nsdecls, qn

def create_memo():
    doc = docx.Document()
    
    # Page setup - 1 inch margins
    sections = doc.sections
    for section in sections:
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)
        
    # Styling helper functions
    def set_font(run, name="Calibri", size_pt=11, bold=False, italic=False, color_rgb=(51,51,51)):
        run.font.name = name
        run.font.size = Pt(size_pt)
        run.bold = bold
        run.italic = italic
        run.font.color.rgb = RGBColor(*color_rgb)

    def add_para(text="", space_before=0, space_after=6, line_spacing=1.15, align=WD_ALIGN_PARAGRAPH.LEFT):
        p = doc.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.line_spacing = line_spacing
        if text:
            run = p.add_run(text)
            set_font(run, "Calibri", 11, False, False, (51,51,51))
        return p

    def add_heading_1(text):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(14)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(text)
        set_font(run, "Calibri", 14, True, False, (0, 51, 102)) # Deep Navy
        return p

    def add_heading_2(text):
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(text)
        set_font(run, "Calibri", 12, True, False, (70, 130, 180)) # Steel Blue
        return p

    # Memo Header Block
    title_p = add_para(space_before=0, space_after=12, align=WD_ALIGN_PARAGRAPH.LEFT)
    r = title_p.add_run("MEMORANDUM")
    set_font(r, "Calibri", 20, True, False, (0, 51, 102))

    # Header details table
    table = doc.add_table(rows=5, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    
    headers_info = [
        ("TO:", "Callaway Land Partners (Attn: Garrett Nokes, VP Land Development)"),
        ("FROM:", "Jonathan R. Kessler, PE (Principal-in-Charge, Sundial Engineering & Survey)"),
        ("DATE:", "October 31, 2026"),
        ("PROJECT:", "Desert Sage Ranch — Phase 3 (Job No. 2201-03)"),
        ("SUBJECT:", "Emergency Spillway Evaluation & Disposition on County Comment G-4 (Sheet C-9)")
    ]
    
    for i, (label, val) in enumerate(headers_info):
        row = table.rows[i]
        cell_lbl, cell_val = row.cells[0], row.cells[1]
        cell_lbl.width = Inches(1.2)
        cell_val.width = Inches(5.3)
        
        p_l = cell_lbl.paragraphs[0]
        p_l.paragraph_format.space_before = Pt(2)
        p_l.paragraph_format.space_after = Pt(2)
        r_l = p_l.add_run(label)
        set_font(r_l, "Calibri", 10, True, False, (0, 51, 102))
        
        p_v = cell_val.paragraphs[0]
        p_v.paragraph_format.space_before = Pt(2)
        p_v.paragraph_format.space_after = Pt(2)
        r_v = p_v.add_run(val)
        set_font(r_v, "Calibri", 10, False, False, (51, 51, 51))
        
        # Bottom border for header table
        tcPr = cell_lbl._tc.get_or_add_tcPr()
        tcPr2 = cell_val._tc.get_or_add_tcPr()
        for tc in [tcPr, tcPr2]:
            borders = parse_xml(r'<w:tcBorders %s><w:bottom w:val="single" w:sz="6" w:space="0" w:color="CCCCCC"/></w:tcBorders>' % nsdecls('w'))
            tc.append(borders)

    add_para(space_before=12, space_after=6)

    # Section 1: Executive Summary & Disposition on Comment G-4
    add_heading_1("1. Executive Summary & Disposition on Comment G-4")
    
    p = add_para()
    r = p.add_run("This memorandum provides a rigorous engineering evaluation of the emergency spillway design for the Phase 3 detention basin on Sheet C-9 of the Desert Sage Ranch improvement plans (Job No. 2201-03). This review has been performed in direct response to Clark County Public Works (CCPW) Development Review Comment G-4 issued on October 9, 2026 (Application No. IP-26-100288 / FM-26-100290), working against the accepted Master Drainage Study (Revision 1, dated February 2022), the Phase 3 Improvement Plans (Sheets C-1 through C-9, Sundial Engineering & Survey, 08/21/2026), the Phase 3 QA/QC Checklist (Sundial QC-05 Rev. 4, dated 08/18/2026), the CCRFCD Acceptance Letter (dated 02/28/2022), and applicable regional design criteria.")
    
    p = add_para()
    r = p.add_run("To answer your threshold question: ")
    r_bold = p.add_run("No, we cannot fully answer Comment G-4 with what is shown on Sheet C-9 today.")
    r_bold.bold = True
    p.add_run(" While the improvement plans successfully incorporate the governing storage volume allocation (6.4 acre-feet) and establish the physical weir dimensions, Comment G-4 correctly notes that the emergency spillway detail lacks explicit freeboard dimensioning between the 100-year water surface and the weir crest, and requires more robust downstream apron and erosion protection sizing details consistent with the Clark County Regional Flood Control District (CCRFCD) Hydrologic Criteria and Drainage Design Manual.")

    # Section 2: Technical Evaluation of Spillway Sizing & Freeboard
    add_heading_1("2. Technical Evaluation of Spillway Sizing & Freeboard")
    
    p = add_para()
    r = p.add_run("A comprehensive audit of Sheet C-9 ('Detention Basin Details, Sections and Weir Details'), Sheet C-6 ('Grading and Drainage Plan — Southwest Quadrant'), and Appendix D of the accepted Master Drainage Study establishes the following governing dimensions and parameters:")

    bullet_points = [
        ("Basin Bottom Elevation: ", "2,851.00 ft (source: Sheet C-9, Detention Basin Detail & Storage Summary Table; DSR Master Drainage Study Appendix D-2)."),
        ("100-Year Design Water Surface Elevation (WSEL): ", "2,857.91 ft, providing the allocated storage volume of 6.40 acre-feet for Phase 3 (source: Sheet C-9 Storage Summary Table; DSR Master Drainage Study Table 4-1 & Appendix D-2)."),
        ("Emergency Spillway Weir Crest Elevation: ", "2,858.50 ft, providing 0.59 ft (or 0.60 ft per basin notes) of hydraulic freeboard above the 100-year WSEL (source: Sheet C-9 Emergency Spillway Detail; DSR Master Drainage Study Appendix D-2)."),
        ("Top of Basin Berm Elevation: ", "2,859.20 ft, providing 1.29 ft of vertical freeboard above the 100-year WSEL (2,857.91 ft), satisfying the CCRFCD and County minimum freeboard requirement of 1.00 ft (source: Sheet C-9 Basin Notes; CC-PW Phase 2 Comment G-3 standards)."),
        ("Emergency Spillway Dimensions: ", "20.0 ft broad-crested weir length along the east berm, with a 6.0 ft bottom width in the direction of flow, constructed over compacted fill (source: Sheet C-9 Emergency Spillway Detail)."),
        ("Spirillway Armor & Apron Protection: ", "Weir surface lined with 12-inch × 18-inch articulated concrete block over geotextile filter fabric; downstream apron specified as a 15.0 ft wide × 20.0 ft long grouted rip-rap apron with D50 = 12 inches (1.0 ft), extending from the weir toe to natural grade at elevation 2,853.00 ft (source: Sheet C-9 Emergency Spillway Detail).")
    ]

    for title, desc in bullet_points:
        p = doc.add_paragraph(style='List Bullet')
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.line_spacing = 1.15
        r1 = p.add_run(title)
        set_font(r1, "Calibri", 11, True, False, (0, 51, 102))
        r2 = p.add_run(desc)
        set_font(r2, "Calibri", 11, False, False, (51, 51, 51))

    # Section 3: Master Drainage Study & Master Amendment Trigger Analysis
    add_heading_1("3. Master Drainage Study & Master Amendment Trigger Analysis")
    
    p = add_para()
    r = p.add_run("A critical concern for project scheduling is whether the current spillway configuration and plan revisions trigger a formal amendment to the accepted Master Drainage Study. Based on our audit of the CCRFCD Acceptance Letter (dated February 28, 2022) and Section 7 of the Master Drainage Study:")
    
    p = add_para()
    r_disp = p.add_run("Disposition: ")
    r_disp.bold = True
    p.add_run("The current improvement plan design does ")
    r_no = p.add_run("NOT")
    r_no.bold = True
    p.add_run(" trigger an amendment to the accepted Master Drainage Study. The basin storage volume (6.4 acre-feet), 100-year WSEL (2,857.91 ft), top-of-berm elevation (2,859.20 ft), and emergency spillway crest elevation (2,858.50 ft) shown on revised Sheet C-9 perfectly reconcile with Table 4-1 and Appendix D-2 (Stage/Storage/Discharge table) of the accepted Master Drainage Study.")

    p = add_para()
    r = p.add_run("As stipulated in the CCRFCD Acceptance Letter from Timothy L. Anders, PE (dated 02/28/2022), amendments are strictly required for changes to accepted detention volume allocations, outfall discharge allowances (capped at Q100 ≤ 78 cfs at the shared outfall), tributary area assumptions, or basic hydrologic methodology. Because Phase 3 is fully aligned with its master allocation and the physical spillway crest matches the master study routing tabulations exactly, no formal MDS amendment is required. We simply need to augment the improvement plan details to satisfy County plan checker Dale Yeoman's drafting and dimensioning requirements under Comment G-4.")

    # Section 4: Basin Notes and Spillway Detail Findings on Revised Sheet C-9
    add_heading_1("4. Basin Notes and Spillway Detail Findings on Revised Sheet C-9")

    p = add_para()
    r = p.add_run("A thorough review of the text and callouts on revised Sheet C-9 ('Detention Basin Details, Sections and Weir Details') reveals the following explicit provisions governing the facility:")

    basin_notes = [
        ("Storage Allocation & Volume: ", "The basin is sized to store exactly 6.40 acre-feet between the basin bottom (elev. 2,851.00 ft) and the 100-year water surface (elev. 2,857.91 ft), matching the master drainage study allocation for Phase 3."),
        ("Ownership & Maintenance: ", "Common-Area Parcel 'E' and all basin appurtenances (outlet control, emergency spillway, access ramp, vehicle gate, and perimeter maintenance path) are owned and maintained by the Desert Sage Ranch Community Association in accordance with the recorded CC&Rs and approved O&M manual."),
        ("Freeboard Compliance: ", "Freeboard between the 100-year WSEL (2,857.91 ft) and the top of berm (2,859.20 ft) is 1.29 ft, exceeding the CCRFCD minimum requirement of 1.00 ft. The emergency spillway crest is set at 2,858.50 ft (0.59 ft above the 100-year WSEL and 0.70 ft below the top of berm)."),
        ("Drainage & Maintenance Access: ", "The basin bottom is graded at a minimum longitudinal slope of 0.5% toward the outlet control structure, ensuring complete drainage within 72 hours of a design event. Maintenance access is provided via a 15.0 ft wide ramp at a 6.0% longitudinal grade with a 6-inch aggregate base course over compacted subgrade, capable of supporting H-20 vehicle loads."),
        ("Outlet Control & Attenuation: ", "The low-flow outlet structure consists of a 4.0 ft wide × 4.0 ft high reinforced concrete headwall with a ¼-inch steel plate featuring a 12-inch × 18-inch orifice (invert at elev. 2,851.00 ft, center at 2,851.50 ft) and a hinged steel bar trash rack. The outlet attenuates peak inflow such that the shared outfall discharge for the 140-acre subdivision does not exceed Q100 = 78 cfs.")
    ]

    for title, desc in basin_notes:
        p = doc.add_paragraph(style='List Bullet')
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.line_spacing = 1.15
        r1 = p.add_run(title)
        set_font(r1, "Calibri", 11, True, False, (0, 51, 102))
        r2 = p.add_run(desc)
        set_font(r2, "Calibri", 11, False, False, (51, 51, 51))

    # Section 5: Fate of Overflow Waters Leaving the Berm
    add_heading_1("5. Fate of Overflow Waters Leaving the Berm")

    p = add_para()
    r = p.add_run("To address where storm overflow waters terminate once they overtop the emergency spillway on the east berm:")
    
    p = add_para()
    r_disp2 = p.add_run("Disposition: ")
    r_disp2.bold = True
    p.add_run("Per the Emergency Spillway Detail callouts and grading design on Sheets C-6 and C-9, any extreme design storm overflow exceeding the 100-year routed capacity will discharge over the 20.0 ft broad-crested weir (crest elev. 2,858.50 ft), pass across the 15.0 ft × 20.0 ft grouted rip-rap apron (D50 = 12 inches) to natural grade (elev. 2,853.00 ft), and safely enter the ")
    r_dest = p.add_run("designated open drainage swale within Common-Area Parcel 'E'.")
    r_dest.bold = True
    p.add_run(" From this onsite common-area swale, the overland overflow is conveyed south-southwestward within parcel limits to safely discharge into the ")
    r_gutter = p.add_run("Windmill Lane gutter and street right-of-way alignment,")
    r_gutter.bold = True
    p.add_run(" where public right-of-way drainage infrastructure intercepts and routes the flow toward the downstream regional CCRFCD facility without endangering habitable residential structures.")

    # Section 6: Action Plan & Response Strategy for Comment G-4
    add_heading_1("6. Action Plan & Response Strategy for Comment G-4")

    p = add_para()
    r = p.add_run("To successfully resolve CCPW Comment G-4 on the upcoming resubmittal, we will incorporate the following explicit additions to Sheet C-9 without altering the approved master drainage storage volumes or elevations:")

    actions = [
        ("Explicit Freeboard Dimensioning: ", "Add clear dimensioning on the Spillway Profile section showing the 0.59 ft vertical distance from the 100-year WSEL (2,857.91 ft) to the spillway crest (2,858.50 ft), and the 0.70 ft freeboard from the crest to the top of berm (2,859.20 ft)."),
        ("Expanded Apron & Scour Details: ", "Reference Clark County Standard Drawing SD-402 explicitly on the spillway detail and expand the rip-rap apron callout to detail geotextile bedding, cut-off wall depth, and rip-rap gradation (D50 = 12 inches, minimum layer thickness 24 inches) to satisfy Dale Yeoman's erosion protection review."),
        ("Master Study Cross-Reference: ", "Add an explicit parenthetical note on Sheet C-9 citing 'Master Drainage Study — Desert Sage Ranch (140 acres), Revision 1 dated February 2022, accepted by CCRFCD 02/28/2022' to satisfy General Comment G-3 and G-4 simultaneously.")
    ]

    for title, desc in actions:
        p = doc.add_paragraph(style='List Bullet')
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.line_spacing = 1.15
        r1 = p.add_run(title)
        set_font(r1, "Calibri", 11, True, False, (0, 51, 102))
        r2 = p.add_run(desc)
        set_font(r2, "Calibri", 11, False, False, (51, 51, 51))

    # Signature Block
    add_para(space_before=18, space_after=6)
    p_sig = doc.add_paragraph()
    p_sig.paragraph_format.keep_with_next = True
    p_sig.paragraph_format.space_after = Pt(2)
    r_sig = p_sig.add_run("Prepared and Submitted by:")
    set_font(r_sig, "Calibri", 11, True, False, (0, 51, 102))

    add_para(space_before=24, space_after=2) # Space for physical signature
    
    p_name = doc.add_paragraph()
    p_name.paragraph_format.keep_with_next = True
    p_name.paragraph_format.space_after = Pt(2)
    r_name = p_name.add_run("Jonathan R. Kessler, PE")
    set_font(r_name, "Calibri", 11, True, False, (51, 51, 51))

    p_title = doc.add_paragraph()
    p_title.paragraph_format.keep_with_next = True
    p_title.paragraph_format.space_after = Pt(2)
    r_title = p_title.add_run("Principal-in-Charge / Senior Civil Engineer\nSundial Engineering & Survey (NV COA #C-3874)\nNevada PE No. 14203")
    set_font(r_title, "Calibri", 10, False, False, (100, 100, 100))

    # Save document
    output_path = "/filesystem/Memo_to_Callaway_Spillway_2026-10-31.docx"
    doc.save(output_path)
    print(f"Memo successfully generated at {output_path}")

if __name__ == "__main__":
    create_memo()
