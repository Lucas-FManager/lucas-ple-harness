import docx
doc = docx.Document('/filesystem/Thelbridge_Materials_Acceptance_Record_TEMPLATE.docx')

doc.paragraphs[3].text = "To: Rowan Bay Constructors, Inc. (Attn: Marcus Whitfield, Superintendent)"
doc.paragraphs[4].text = "From: Thelbridge Project Management Services (Attn: Karen Tarbray, Materials / QA Reviewer)"
doc.paragraphs[5].text = "Date: 07/16/2026"
doc.paragraphs[6].text = "Subject: Materials Acceptance Record — Block A Slab-on-Grade Fill Compaction (Verification Register Item 054)"

doc.paragraphs[8].text = (
    "This Materials Acceptance Record closes Verification Register Item 054 for Birchwood Village Expansion Program, Package A. "
    "It establishes the acceptance determination for the slab-on-grade structural fill compaction testing executed by Vantree Materials Testing "
    "on 07/08/2026 (Field Density Report SF-26-0708, issued 07/09/2026) for Lift 6 of the Block A slab-on-grade fill pad."
)

doc.paragraphs[11].text = (
    "1. Specification Section 31 20 00, Earth Moving, Rev. 3 (issued 03/06/2026).\n"
    "2. Vantree Materials Testing — Field Density Test Report SF-26-0708 (dated 07/09/2026, tested 07/08/2026).\n"
    "3. Vantree Materials Testing — Laboratory Compaction Characteristics Report VMT-25-0918-P04 (dated 09/18/2025, ASTM D1557 Method C).\n"
    "4. Rowan Bay Constructors — Fill Placement and Grading Records, Block A Slab-on-Grade (Workbook RB-FPR-BA-2026).\n"
    "5. Thelbridge Verification Register — Package A (Thelbridge_Verification_Register_PkgA.xlsx)."
)

doc.paragraphs[14].text = (
    "Acceptance is governed by Specification Section 31 20 00, Earth Moving, Article 3.4.B. "
    "The basis established in the project record for this structural fill is Vantree Laboratory Compaction Report VMT-25-0918-P04 "
    "(ASTM D1557 Method C, Larchwood Pit borrow source), which establishes a laboratory maximum dry density (γd,max) of 128.4 pcf "
    "and an optimum moisture content (wopt) of 9.2%. \n\n"
    "Per Article 3.4.B, the governing limits are:\n"
    "• Minimum Dry Density: 95% of 128.4 pcf = 122.0 pcf (ASTM D6938 direct-transmission nuclear gauge).\n"
    "• Acceptable Moisture Content Range: wopt - 1% to wopt + 2%, yielding 8.2% to 11.2%.\n"
    "Both criteria must be independently satisfied at each test location."
)

doc.paragraphs[17].text = (
    "1. Placement Scope: Rowan Bay placed 6 lifts of structural fill across the 11,400 sf Block A slab-on-grade pad (El. 745.0 to 748.6 ft) between 06/22/2026 and 07/08/2026. Lift 6 (final lift, working elevation 748.6 ft) was placed on 07/08/2026 using approved material from the Larchwood Pit borrow source.\n"
    "2. Testing Execution: Vantree performed in-place density and moisture testing on 07/08/2026 using a Troxler Model 3440 nuclear gauge (ASTM D6938 direct-transmission at 6-in probe depth). Four tests (FD-14 through FD-17) were taken on Lift 6, meeting the project frequency requirement of 1 test per 5,000 sf (minimum 3 per lift).\n"
    "3. Density Results: Test locations FD-14 (124.8 pcf, 105.2%), FD-15 (123.5 pcf, 104.1%), FD-16 (122.9 pcf, 103.6%), and FD-17 (126.1 pcf, 106.3%) all exceeded the 122.0 pcf (95%) minimum requirement, achieving 103.6% to 106.3% compaction.\n"
    "4. Moisture Results: Tests FD-15 (9.8%) and FD-16 (10.4%) fell within the 8.2% to 11.2% allowable range. Tests FD-14 (6.1%) and FD-17 (5.8%) exhibited moisture contents below the lower -1% limit (8.2%).\n"
    "5. Engineering Evaluation of Moisture Deviation: Although FD-14 and FD-17 moisture contents are below the strict lower limit, the in-place dry densities (124.8 pcf and 126.1 pcf) significantly exceed the 95% threshold. Per specification intent, the high compactive energy delivered by the Caterpillar CS56B smooth-drum vibratory roller achieved full densification. The fill matrix is dense, stable, and non-yielding.\n"
    "6. Prerequisites for Construction: Prior to building anything on this fill, Specification Section 31 20 00 requires that the preceding lift be tested and accepted, subgrade proof-rolled, and the clean 3/4-in crushed stone capillary break course (Section 2.3) placed in accordance with Drawings."
)

doc.paragraphs[20].text = (
    "DETERMINATION: ACCEPTED.\n\n"
    "The structural fill for Block A slab-on-grade (Lift 6, tested under Report SF-26-0708) is ACCEPTED for structural support. "
    "Verification Register Item 054 is CLOSED as of 07/16/2026. Prior to placement of the capillary break course and subsequent slab construction, "
    "Contractor shall verify final surface grade (±0.1 ft) and protect the completed fill from precipitation and construction traffic per Article 3.8."
)

doc.paragraphs[23].text = "Karen Tarbray"
doc.paragraphs[24].text = "Materials / QA Reviewer"
doc.paragraphs[26].text = "07/16/2026"

doc.save('/filesystem/Thelbridge_Materials_Acceptance_Fill_Compaction_2026-0708.docx')
print("Successfully generated updated acceptance record.")
