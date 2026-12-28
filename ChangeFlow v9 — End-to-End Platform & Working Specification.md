# **ChangeFlow v9 — End-to-End Platform & Working Specification**

Folder-First PCN-to-Readiness Orchestration with Forward-Only Event Ledger, Configurable Plant Playbooks & Universal Multimodal Intake

Document Status: Working Baseline (December 2026\) \| Companion Research: [End-to-End Real-World PCN Operations & Engineering Research](https://docs.google.com/document/d/13CEP2oFC8dtIEHalzTtbhisiPg1ANS7rTNohENbKdoI/edit?usp=drivesdk&ouid=107007516656652986697)

# **1\. Product Purpose & Operating Model**

ChangeFlow is an Agentic PCN-to-Readiness Orchestration Platform for manufacturing (automotive Tier-1/2, electronics/EMS, industrial, aerospace/defense, and medical). It sits in front of messy, unstructured supplier notices, shop-floor messages, PDFs, spreadsheets, and call transcripts, and coordinates execution toward systems of record (PLM, ERP, MES/WMS) without forcing rigid, linear workflows or overwriting historical facts.

## **Core Design Principles**

* **Folder-First Simplicity ("Drop It Where It Belongs"):** Every workspace area behaves like a clean folder without numbered prefixes (`01_`/`02_`), without folder icons, and without duplicate horizontal navigation bars inside PCN headers. Navigation uses a single left sidebar tree plus top breadcrumbs.  
* **Forward-Only Event Ledger (Zero Time Travel):** Past facts, approved quantities, and completed readings are immutable once logged. New reality updates append a new timestamped event and ripple forward—flagging affected approvals as STALE and spawning remediation tasks—rather than silently editing or rewriting history.  
* **State-Driven Dynamic Branching:** Real-world PCNs do not follow a single linear pipeline or a spaghetti node graph. Instead, every case exposes three living readiness buckets: Done & Locked (Immutable), Active / Blocked Now, and Future Remaining.  
* **Zero Hardcoded Industry Timelines or Caps:** Every acknowledgment window, qualification lead time, DoA approval ceiling, and shop-floor gate comes from configurable per-plant Playbooks & Rules.  
* **Universal Multimodal Intake:** Inputs are not restricted to CSVs. Teams ingest PDFs, reel/label images, emails, WhatsApp/Slack messages, CCB call transcripts, CSV/TSV exports, and JSON feeds directly where they belong.

# **2\. Workspace Structure & Navigation (Unified for All Users)**

Every user sees the exact same clean left-sidebar tree so handoffs, ownership, and unassigned bottlenecks stay visible across Quality, Purchasing, SMT/Process, Finance, and CCB leadership:

| Sidebar Folder | Purpose | Primary Actions |
| :---- | :---- | :---- |
| Inbox | Unsorted drop zone for any file or pasted message (PDF, image, CSV, JSON, email, WhatsApp, transcript). | Drag-and-drop files or paste text; auto-detects MPN/PCN/table type; 1-click File into PCN, Create New PCN, Import to Plant Data, or Discard. |
| My Work | Personal action queue showing only items waiting on the currently active user role. | Approve/Reject gates, complete tasks, jump directly to linked PCNs. |
| Team & Pending | Shared visibility queue for every user across all team members plus Unassigned items. | Filter by owner (including Unassigned), nudge overdue owners, reassign tasks. |
| Active PCNs | Open supplier change cases, each expanding into 6 clean views. | Click "+ New PCN" to upload a notice, paste text to auto-parse fields, or enter manually; auto-links matching plant data. |
| Plant Data | Live editable stock, PO, and consumption tables (SAP/PLM/EMS exports). | Upload .csv/.tsv/.json, paste from Excel/Sheets, click any cell to edit inline, add/delete rows, and click "Recalculate Active PCNs". |
| Playbooks & Rules | Per-plant governance rules, industry standards, DoA ceilings, and notice windows. | Edit NCNR LTB caps, E\&O write-off caps, acknowledgment windows, and OEM PSW requirements live. |
| Completed Archive | Closed minor PCNs and completed cutovers retained for permanent audit trail. | Read-only review of historical decisions, readings, and ledger events. |

# **3\. Folder-First Ingestion Architecture (All 5 Real Entry Paths)**

v9 eliminates overlapping dropdown modals ("+ Drop Input" and preset-only reality updates) so every input enters directly through its own folder:

| Ingestion Type | Location | Supported Real Inputs | Automatic Behavior |
| :---- | :---- | :---- | :---- |
| Unsorted Drops | Inbox (top of sidebar) | Drag-and-drop files (.pdf, .png, .jpg, .csv, .tsv, .json, .txt, .md, .eml) or pasted raw text. | Scans filename and text for matching active MPN/IPN/PCN IDs, tabular structure, or EOL/PCN keywords, showing a 1-click filing suggestion. |
| PCN Creation | Active PCNs ("+ New PCN") | Notice file upload, pasted notice text with "Parse Fields from Text", or manual quick-fill. | Extracts PCN ID, Supplier, MPN, Change Summary, and dates (Ack/LTB/Cutover); applies Playbook defaults; writes EVT-01 to the new PCN ledger. |
| Evidence / Case Files | Inside any PCN → Original Files | Drag-and-drop / "+ Upload" (PDF, image, CSV, JSON, email, text) or "+ Paste Note" (WhatsApp, Email, Slack, CCB Call Transcript, Lab Note). | Stores file directly inside that PCN's folder with preview (inline image, PDF copy download, formatted table, or text) and appends an INPUT\_ADDED event to the ledger. |
| Forward Reality Events | Inside any PCN → Overview & Live Ledger ("+ Log Update") | Free-text summary, Source/Channel, optional proof reference, and optional structured impact (Note only, Schedule \+/- wks, Plant stock/burn, Budget line, Shop-Floor Reading, or External OEM Gate). | Previews exact forward ripple before committing; appends an immutable timestamped event; marks affected approvals STALE or spawns remediation tasks without altering past events. |
| Plant Data Updates | Plant Data ("+ Upload / Paste Table", inline cell edit, "+ Add Row") | Real .csv/.tsv/.json file upload, direct Excel/Sheets copy-paste, or clicking any table cell to edit inline. | Tracks Last Updated timestamp; clicking "Recalculate Active PCNs" pushes updated usable stock, QA hold, and weekly burn into matching active PCNs and appends a PLANT\_SYNC event to each affected ledger. |

## **Automatic Ledger Coupling**

Logging a reading result in Shop-Floor & Readings, updating a cost line in Plant Impact & Budget, or changing an external gate in Cutover & Audit automatically appends the corresponding forward event—zero double-entry required.

# **4\. Forward-Only Event Ledger & Ripple Mechanics**

## **Why Linear Progress Bars Fail in Manufacturing**

Real PCNs run parallel workstreams (Purchasing LTB quotes, Quality lab aging, SMT pilot runs, OEM PPAP reviews) that frequently loop backward on a single branch (e.g., an AOI false-call failure or OEM PFMEA mismatch) while other branches stay valid.

## **Append-Only Event Record Schema**

* **Event ID:** Sequential, immutable identifier (e.g., EVT-01, EVT-02, ...).  
* **Timestamp & Actor:** Date/time coupled with the active user role or live system sync.  
* **Event Type:** `EXTRACTION`, `INPUT_ADDED`, `FACT_LOCKED`, `READING_PASS`, `READING_FAIL`, `REALITY_UPDATE`, `EXTERNAL_REJECT`, `TASK_ASSIGN`, `PLANT_SYNC`.  
* **Summary:** Human-readable statement detailing the operational occurrence.  
* **Supersedes Reference:** Optional pointer to the earlier fact/event replaced going forward (e.g., NULL burn or EVT-02).  
* **Forward Ripple:** Computed downstream consequence (changed float, STALE approval flag, spawned task, or recalculated cover).

## **Three Supported Forward-Ripple Patterns**

* **Schedule Slip (+W weeks):** Extends qualification duration (e.g., 12w → 15w), flags previously approved LTB POs as STALE — Needs Re-Confirmation, and spawns a Purchasing task to expand coverage and extend the supplier Hold Letter.  
* **Reading Fail (Shop-Floor Loop):** Marks the specific reading FAIL (e.g., AOI false calls at 18.4% vs \< 0.5% limit), leaves unrelated completed checks (e.g., EIA-481 Pin-1 orientation, reflow profile) untouched, and branches a blocking remediation task directly to SMT/Process.  
* **External Rejection (OEM / Agency Gate):** Sets the external gate to REJECTED (e.g., PPAP Level 3 PFMEA mismatch) and spawns a Quality remediation loop without resetting Warehouse quarantine or Purchasing PO holds.

# **5\. The 6 Clean PCN Views (Inside Every PCN Folder)**

1. **Overview & Live Ledger:** Displays the 3 living readiness buckets (Done & Locked, Active / Blocked Now, Backward Critical-Path Float calculation), the "+ Log Update" button, and the complete append-only Forward-Only Event Ledger.  
2. **Original Files:** Two-column evidence vault with direct file upload, drag-and-drop zone, inline "+ Paste Note" composer, file previewer (images, text, PDFs, structured tables), and append-only Extracted Facts list with 1-click "+ Task" escalation.  
3. **Plant Impact & Budget:** Per-plant usable stock, QA Hold, CM consignment stock (excluded from usable cover until verified), weekly burn rate (with inline "Pin Burn" for missing values like NULL), calculated cover and deficit weeks, interactive bridge/transfer simulator, and Playbook-checked budget table (LTB Material, Lab NRE, Pilot Run, E\&O Reserve).  
4. **Shop-Floor & Readings:** Technical verification matrix tailored to the change vectors (e.g., Matte Sn plating vs NiPdAu), tracking target limits, measured actuals, owner, and PASS/FAIL/PENDING status with automatic ledger logging.  
5. **Approvals & Tasks:** Two-part execution board separating formal DoA & Engineering Approvals (including STALE re-confirmation banners with reason text) from active and completed tasks assigned to named owners or Unassigned.  
6. **Cutover & Audit:** Tracks external customer/agency gates (e.g., AIAG PPAP Level 3 PSW, SREA), MES lot/date-code breakpoint logic (old revision end \= new start − 1), disposition plan (Use-Up / Segregate / Scrap), and full audit trail readiness.

# **6\. Configurable Plant Playbooks & Real-World Governance**

No two industries or plants share the same notice rules, shop-floor cadences, or spending limits. ChangeFlow v9 stores governance parameters per plant inside Playbooks & Rules:

| Playbook Field | Example: Pune Electronics (IN01) | Purpose in Orchestration |
| :---- | :---- | :---- |
| Standard / Regime | IATF 16949 / AIAG PPAP Level 3 | Sets required customer submission package and audit retention. |
| Production Pattern | High-Mix SMT (Weekend Pilot Slots) | Accounts for non-linear scheduling constraints on pilot builds. |
| Minimum Notice Window | 180 days (Automotive MSA) | Flags short-notice PCNs against contractual notice expectations. |
| NCNR LTB Cap | \$50,000 USD (editable live) | Triggers Finance Controller approval gate when LTB quotes exceed cap. |
| E\&O Write-Off Cap | \$10,000 USD (editable live) | Enforces separate approval asymmetry for scrap/obsolescence reserves. |
| External PSW Required | Yes | Activates OEM PPAP Level 3 / PSW tracking gate in Cutover & Audit. |

## **Verified Industry & Financial Benchmarks Grounding the Platform**

* **Lifecycle & Silent EOLs:** JEDEC J-STD-046 defines 30-day acknowledgment and 90-day FSD baselines, while automotive MSAs often extend to 180 days ([Utmel Semiconductor PCN Checklist](https://www.utmel.com/blog/categories/semiconductor/semiconductor-pcn-review-checklist-from-notification-to-engineering-sign-off)); 52% of 2025 EOL events (621,909 parts) had no PCN ([O2 AI Glossary](https://o2tech.ai/glossary)). Related frameworks include [ZVEI PCN Guideline V5.1](https://www.zvei.org/fileadmin/user_upload/Presse_und_Medien/Publikationen/2024/August/PCN/Guideline-for-Customer-Notifications-PCN-V5-1-2024-07-24-FINAL_Update.pdf), [VDA 2:2026](https://www.en-standard.eu/vda-2-quality-assurance-for-supplies/), AIAG PPAP Level 3 (18 elements, 300-piece run, PSW submitted \>=45 days pre-SOP — [GovernanceDocs PPAP Levels](https://governancedocs.com/ppap-submission-levels/)), and FDA QMSR / ISO 13485:2016 effective Feb 2, 2026 ([FDA QMSR FAQs](https://www.fda.gov/medical-devices/quality-management-system-regulation-qmsr/quality-management-system-regulation-frequently-asked-questions)).  
* **Shop-Floor Parameters:** EIA-481 Pin-1 Q1–Q4 orientation and 0.1–1.0 N peel force ([G.M Reels EIA-481 Guide](https://www.guannming.com/en/insights/smt-plastic-reel-eia-481-standard-guide)); IPC-7525 stencil area ratio \>=0.66 ([Aivon IPC-7525B Guide](https://www.aivon.com/blog/smt-stencil/smt-stencil-design-demystified-a-practical-guide-to-ipc7525b/)); SAC305 reflow 240–250 °C peak, 40–90 s TAL, ΔT \< 10 °C ([AtlasPCB Reflow Optimization](https://www.atlaspcb.com/blog/reflow-soldering-profile-optimization-lead-free-pcb-assembly/)); J-STD-002 8 h steam aging for Matte Sn vs 1 h for NiPdAu; J-STD-033 MSL 3 floor life 168 h (max 2× 125 °C bakes); AOI false calls up to 50% on Matte Sn with \<0.5% / 500 ppm target ([AtlasPCB AOI & SPI Guide](https://www.atlaspcb.com/blog/aoi-spi-inspection-pcb-assembly-quality-control/)); X-Ray BGA voiding Class 3 \<25%; IMC 1–3 µm (\>5 µm brittle); JESD201A whisker limits (Class 2 \<=45 µm, Class 3 \<=40 µm).  
* **Financial & DoA Controls:** Inventory carrying cost 20–30%/year; EMC pre-scan \$500–\$2,000 vs formal lab up to \$10,000/day; UL file updates \$2,000–\$5,000+; India EMS lost line capacity ₹20–30 lakh/week; permanent E\&O write-down under ASC 330-10-35-14; DoA write-off asymmetry where scrap/write-off limits (₹2–10 lakh) are far tighter than purchasing limits (₹25–50 cr) ([Averoic India DoA Benchmark](https://averoic.com/insights/approval-limits-india-benchmark)).

# **7\. End-to-End Working Walkthrough: PCN-2026-ST-0841**

## **Case Profile**

ApexSemi Microelectronics STM32F407VGT6TR → STM32F407VGT6 (IPN-10042). Simultaneous Fab 3 → Fab 7 (Crolles) transfer and NiPdAu → 100% Matte Sn plating change. Classified Route C (Full Lab \+ Hold Letter). Ack Deadline: 2027-01-09 \| LTB Cutoff: 2027-03-15 \| Cutover: DC 2714 (2027-04-01) \| Annual Revenue Exposed: \$25.11M.

## **Plant Baseline & Critical-Path Float**

* **Pune Electronics (IN01):** 14,200 EA usable stock (4,200 EA excluded on QA Hold Lot 2648A9-MY; 3,200 EA at FlexTech CM pending date-code check). Weekly burn: 2,840 EA/wk → 5.0 weeks cover vs 16 weeks total critical path (12w Lab/Qual \+ 4w OEM PPAP review) \= \-11 weeks float.  
* **Chennai (IN02):** 19,500 EA usable stock at 1,500 EA/wk → 13.0 weeks cover.  
* **Stuttgart (DE01):** 6,800 EA usable stock (500 EA on QA Hold); weekly burn initially NULL (flagged Unassigned until pinned or updated in Plant Data).  
* **Budget Exposure:** \$92,400 NCNR LTB (exceeds Pune \$50,000 cap → Finance gate) \+ \$6,500 lab testing \+ \$3,200 pilot run \+ \$17,556 E\&O reserve (exceeds \$10,000 cap → separate write-off approval).

## **Live Step-by-Step Flow in ChangeFlow v9**

1. **Triage Unsorted Input (Inbox):** Open Inbox and review the pending WhatsApp message from FlexTech Pune confirming all 3,200 consignment pcs are pre-cutover DC 2640 (Fab 3 / NiPdAu). Click "File into PCN" to attach it directly to PCN-2026-ST-0841 / Original Files and append an INPUT\_ADDED ledger event.  
2. **Verify Live Stock & Fix Missing Burn (Plant Data):** Open Plant Data, click Stuttgart's NULL burn cell, type 650, press Enter, and click "Recalculate Active PCNs". A PLANT\_SYNC event appends to the ledger and recalculates DE01 cover at 10.5 weeks.  
3. **Log a Late Reality Event (Overview & Live Ledger):** Click "+ Log Update", enter a \+3 week Fab 7 sample delay (Email \#6), and select Schedule impact (+3w) with "Flag approved LTB PO STALE" checked. Prior history stays frozen while qual extends 12w → 15w, APR-02 flips to STALE, and a forward task spawns for Purchasing (Vikram Joshi) to expand the LTB quote and extend the Hold Letter.  
4. **Capture Shop-Floor Reading Failure (Shop-Floor & Readings):** Record an AOI false-call spike of 18.4% (vs \<0.5% limit) on Matte Sn. The ledger logs READING\_FAIL and branches a blocking lighting/tuning task to SMT (Arjun Patel) without invalidating completed Pin-1 or reflow checks.  
5. **Enforce Budget & Playbook Caps (Playbooks & Rules):** Adjust NCNR or E\&O caps in Playbooks & Rules; Plant Impact & Budget immediately re-evaluates which Finance DoA gates trigger.  
6. **Close Cutover & Audit Trail (Cutover & Audit):** Track OEM PPAP Level 3 PSW status, lock MES breakpoint (old rev end \= new start − 1), and retain the complete append-only ledger in Completed Archive once executed.

# **8\. Role-Based Access & Team Visibility**

ChangeFlow v9 supports instant role switching in the top bar while keeping all folders visible for cross-functional alignment:

* **CCB Admin:** Full workflow visibility, task assignment, intake filing, Playbook edits, and event logging.  
* **SQE Quality (Priya Menon):** Quality readings, PPAP/OEM gates, and incoming inspection sign-off.  
* **Buyer / Planner (Vikram Joshi):** LTB quotes, PO risk holds, allocation transfers, and supplier hold letters.  
* **SMT Process (Arjun Patel):** Feeder orientation, stencil, reflow, and AOI/SPI reading logs.  
* **Finance Controller (Neha Verma):** NCNR LTB and E\&O write-off DoA approvals triggered by Playbook caps.  
* **Read-Only Auditor:** Full access to every file, reading, approval, and immutable ledger event with all mutation controls hidden.

# **9\. Deliverable Reference Index**

* **Active Interactive Platform:** ChangeFlow v9 (changeflow\_v9\_folders.html in Canvas) — self-contained browser app with real Inbox drag-and-drop, "+ New PCN" parsing, Original Files upload/paste, custom "+ Log Update" forward-only ledger, editable CSV/TSV/JSON Plant Data, Playbooks & Rules, and all 6 PCN views.  
* **Prior Research Document:** [End-to-End Real-World PCN Operations & Engineering Research](https://docs.google.com/document/d/13CEP2oFC8dtIEHalzTtbhisiPg1ANS7rTNohENbKdoI/edit?usp=drivesdk&ouid=107007516656652986697)  
* **Embedded Test Pack Case Files:** ApexSemi PCN-2026-ST-0841 (PDF, LTB quote spreadsheet, 5-message email thread, scanned Pune QA-hold reel label), SILENT-2026-TI-019 (TPS54331DR silent NRND), and PCN-2026-IF-0408 (archived Route A minor PCN).

# **10\. Recommended Next Production Engineering Steps**

1. **Persistent Event Store:** Back the Forward-Only Event Ledger with an append-only Postgres/event table (storing `event_id`, `supersedes_id`, `actor`, `source_channel`, `payload_json`, `created_at`) and enforce immutability at the database permission layer.  
2. **Live ERP/PLM/MES Connectors:** Replace manual CSV/JSON upload with scheduled sync adapters (SAP S/4HANA stock/PO/MMR, Arena/Windchill BOM/AML, EMS consignment APIs) that emit PLANT\_SYNC events only on delta changes.  
3. **Multimodal Extraction Pipeline:** Wire Inbox and Original Files drops to OCR \+ LLM extraction returning typed JSON with confidence scores and human-in-the-loop review before committing extracted facts.  
4. **Automated Ripple Rule Engine:** Externalize Playbooks & Rules into declarative policy rules so schedule slips, reading failures, and cap breaches automatically compute stale-approval lists and branch task ownership.  
5. **External Stakeholder Portal:** Add scoped, token-authenticated upload links for suppliers (Hold Letters, FMD/CoC, sample tracking) and OEM customers (PPAP/SREA feedback) that land directly in the case's Inbox and ledger.

