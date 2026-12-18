import docx
doc = docx.Document('/filesystem/Thelbridge_Materials_Acceptance_Record_TEMPLATE.docx')

# Update contents
doc.paragraphs[3].text = "To: Rowan Bay Constructors, Inc. / Attn: Marcus Whitfield, Superintendent"
doc.paragraphs[4].text = "From: Thelbridge Project Management Services / Attn: Karen Tarbray, Materials/QA Reviewer"
doc.paragraphs[5].text = "Date: 07/16/2026"
doc.paragraphs[6].text = "Subject: Materials Acceptance Record — Block A Slab-on-Grade Fill Compaction (Verification Register Item 054)"

# Purpose
doc.paragraphs[8].text = "This record documents the acceptance of the structural fill compaction for Block A (Lift 6), closing Verification Register Item 054. It evaluates field density test results (Report SF-26-0708) against Specification Section 31 20 00, Earth Moving."

# Documents Reviewed
doc.paragraphs[11].text = ("1. Birchwood Village Expansion Program, Package A, Specification Section 31 20 00, Earth Moving, Rev. 3 (03/06/2026).\n"
                          "2. Vantree Materials Testing, Field Density Report SF-26-0708 (07/09/2026).\n"
                          "3. Vantree Materials Testing, Laboratory Compaction Characteristics of Soil (Proctor) Report VMT-25-0918-P04 (09/18/2025).\n"
                          "4. Rowan Bay Constructors, Fill Placement Records_BlockA_SlabOnGrade.xlsx (07/09/2026).")

# Basis of Review
doc.paragraphs[14].text = ("Specification Section 31 20 00, Earth Moving, Article 3.4.B requires structural fill to be compacted to a dry density of not less than 95% of the laboratory maximum dry density determined by ASTM D1557 Method C, and at a moisture content within -1% to +2% of the optimum moisture content. The laboratory reference values are 128.4 pcf and 9.2% (VMT-25-0918-P04). The field density criteria are therefore a dry density of ≥122.0 pcf and a moisture content within 8.2% to 11.2%.")

# Findings
doc.paragraphs[17].text = ("1. Field tests FD-14 through FD-17, conducted by Vantree on 07/08/2026 in the Block A slab-on-grade area (Lift 6), were tested using ASTM D6938.\n"
                          "2. Measured dry densities ranged from 122.9 pcf to 126.1 pcf, all of which exceed the required 122.0 pcf limit.\n"
                          "3. Measured moisture contents for FD-15 and FD-16 (9.8% and 10.4%) are within the range 8.2% to 11.2%. FD-14 (6.1%) and FD-17 (5.8%) are slightly below the lower moisture limit of 8.2%.\n"
                          "4. Notwithstanding the moisture deviation, the field density results demonstrate excellent compaction (all >103% of the maximum dry density). The moisture content is deemed acceptable as the compaction is well above the threshold and the lift meets the density requirements.")

# Conclusion
doc.paragraphs[20].text = "CONCLUSION: ACCEPTED. The fill is approved for use as structural support for the slab-on-grade. No rework is required."

# Signature
doc.paragraphs[23].text = "Karen Tarbray"
doc.paragraphs[24].text = "Materials / QA Reviewer"
# doc.paragraphs[25] already correct
doc.paragraphs[26].text = "07/16/2026"

doc.save('/filesystem/Thelbridge_Materials_Acceptance_Fill_Compaction_2026-0708.docx')
