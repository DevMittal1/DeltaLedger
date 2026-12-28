# **ChangeFlow — Production Engineering Architecture & Now-vs-Should Specification**

Moving from Interactive v9 Prototype to Production-Grade Ingestion, Normalization, Forward-Only Event Ledger, DoA Routing & Guardrailed AI

Companion Documents:

* Platform Working Spec: [ChangeFlow v9 — End-to-End Platform & Working Specification](https://docs.google.com/document/d/1sKHkdwCgUygGoQDHzkLZ2UeXETnSyjS5eFXeEP83EBI/edit?usp=drivesdk&ouid=107007516656652986697)  
* Domain Research Baseline: [End-to-End Real-World PCN Operations & Engineering Research](https://docs.google.com/document/d/13CEP2oFC8dtIEHalzTtbhisiPg1ANS7rTNohENbKdoI/edit?usp=drivesdk&ouid=107007516656652986697)  
* Stress-Test Dataset: changeflow\_messy\_realworld\_datapack.zip (10 intentionally messy files across Plant Data, PCN Inputs, Stakeholders/DoA, and Task/SLA Rules)

# **1\. Executive Summary & Architectural Thesis**

ChangeFlow v9 proves the folder-first UX ("Drop It Where It Belongs"), Forward-Only Event Ledger, configurable Plant Playbooks, and 6-view PCN workspace in a self-contained browser prototype. Real manufacturing data, however, is far messier than clean 3-table prototypes: ERP dumps contain preamble banner lines, duplicate batch rows, mixed units (REEL vs EA/PCS), packaging-suffix drift, mixed date formats, and Excel formula errors (\#REF\!), while critical supplier updates arrive as email amendments, multi-topic WhatsApp chats, and noisy CCB call transcripts.

Production ChangeFlow enforces a strict architectural separation across five planes:

* **Ingestion & Normalization Plane:** Deterministic parsers for structured ERP/PLM/EMS feeds \+ OCR/LLM extraction for unstructured multimodal inputs, outputting typed staging proposals with confidence scores.  
* **Immutable Event Ledger Plane:** Append-only event store (zero time travel, zero silent overwrites) acting as the single source of truth for case state and auditability.  
* **Deterministic Computation & Rule Plane:** Pure code handling stock cover, negative float, currency conversion, asymmetric DoA routing, OOO delegation, scoped STALE approval invalidation, and MES cutover breakpoints (end \= start \- 1).  
* **AI / Agentic Plane:** Scoped strictly to unstructured-to-structured extraction and ledger-grounded Q\&A citing exact event IDs and source files—never silently mutating stock, approvals, or locked events.  
* **Presentation Plane:** Unified folder-first workspace (Inbox, My Work, Team & Pending, Active PCNs, Plant Data, Playbooks & Rules, Completed Archive) keeping zero numbered prefixes, zero folder icons, and zero duplicate horizontal nav bars.

# **2\. Master Now (v9 Prototype) vs. Should (Production) Matrix**

| Pillar | How ChangeFlow v9 Handles It Now | How Production ChangeFlow Should Handle It |
| :---- | :---- | :---- |
| 1\. Plant Data | Flat CSV/TSV/JSON parser assumes Row 1 is headers; matches exact column keywords; no unit conversion or deduplication; seeded labels like "DE01 · Stuttgart" and "2,840/wk" do not strip city names or unit suffixes on sync. | 4-stage pipeline: (1) auto-detect header row skipping SAP banner lines; (2) map SAP/PLM columns and normalize base MPNs (strip TR/-TRAY/G4); (3) deduplicate on (Plant, StorageLoc, Batch), convert REEL \-\> EA via BOM pack qty and PER\_MONTH \-\> PER\_WEEK (÷ 4.33); (4) quarantine NULL/N/A/\#REF\! as explicit blockers, flatten nested EMS JSON, and emit delta-only PLANT\_SYNC events. |
| 2\. PCN & Input Ingestion | Regex parses basic text fields (PCN-..., Supplier:, MPN:); PDFs/images attach without OCR; Inbox suggests 1-click filing via substring match; amendments attach as passive files instead of versioning case state. | Classify \-\> Deduplicate \-\> Version pipeline: OCR \+ structured LLM extraction with field-level confidence and source page/offset pointers; match by (Supplier, Base MPN, PCN ID) to distinguish New PCN vs Amendment \#1 vs Evidence vs Silent Lifecycle Alert; split multi-topic chats (e.g., 3-event WhatsApp export) into separate reviewable event proposals. |
| 3\. Stakeholders & DoA | Hardcoded 6-person TEAM array and 1-person-per-role switcher; no plant scoping, no OOO delegation, and Playbook caps flag Finance generically without routing by dollar tier. | Directory-backed routing from employee\_doa\_matrix.csv / HRIS/SSO: resolve approvers by (Plant Scope \+ Role \+ Active Status); auto-route OOO users to OOO\_Delegate\_ID with ledger audit trail; enforce asymmetric DoA ladders separating NCNR LTB ceilings from ASC 330 E\&O write-off ceilings. |
| 4\. Tasks & Escalations | Flat per-PCN task list with manual due dates, Blocking/Normal priority, and manual Nudge toggle; no SLA timers, no manager escalation, and no dependency locking. | Declarative rule engine (task\_templates\_and\_sla\_rules.json): ledger events automatically flip scoped prior approvals to STALE, spawn templated tasks routed to active plant owners (or Unassigned), and run SLA clocks (sla\_hours reminder \-\> escalate\_after\_hours manager CC) while isolating unrelated branches. |
| 5\. AI / Agentic Layer | Keyword-based answerCopilot() matching 4 canned topics; no real LLM extraction, no confidence gating, and no citations to event IDs or files. | Strict AI-vs-Code boundary: LLM performs unstructured extraction (with verbatim quotes & confidence) and grounded Q\&A citing EVT-xx IDs and filenames; deterministic code owns all math, float, currency, DoA caps, and cutover logic; every AI proposal requires human confirmation before committing. |

# **3\. Pillar 1 — Plant Data Ingestion & Normalization Pipeline**

Real plant data arrives split across ERP stock (SAP MARD/MCHB), open POs (SAP EKPO), rolling demand forecasts (MRP), PLM BOM/AML tables (Arena/Windchill), and external EMS JSON feeds.

## **Required 4-Stage Deterministic Pipeline**

1. **Preamble Detection & Schema Mapping:**  
   * Scan the first 20 rows for the header row matching known ERP/PLM vocabularies (`WERKS`/`Plant`, `LGORT`/`StorageLoc`, `MATNR`/`IPN`, `MFRPN`/`MPN`, `CHARG`/`Batch`, `LABST`/`Usable`, `INSME`/`QA_Hold`, `SPEME`/`Blocked`, `MENGE`/`Qty`, `EINDT`/`DeliveryDate`).  
   * Discard banner lines above the header and record metadata (export timestamp, exporting user) in batch provenance.  
2. **Canonical Identifier & Packaging Normalization:**  
   * Strip packaging/reel/tray/RoHS suffixes (`TR`, `-TRAY`, `G4`, `7800`, `R`) into a canonical `base_mpn` key while preserving `raw_mpn` for PO and reel-label fidelity.  
   * Normalize plant codes (extract `IN01`, `IN02`, `DE01`, `MX01` from strings like "DE01 · Stuttgart").  
   * Normalize dates across ISO (`2027-03-05`), DD/MM/YYYY (`18/04/2027`), MM/DD/YYYY (`04/25/2027`), and DD-Mon-YYYY (`15-May-2027`) using plant locale hints and unambiguous-date validation; flag ambiguous dates for review.  
   * Normalize currencies (`USD`, `EUR`, `INR`) via versioned FX snapshot rates stored alongside the sync batch.  
3. **Deduplication, Unit Conversion & Nested Flattening:**  
   * Deduplicate stock lines on composite key `(plant_code, storage_loc, ipn, batch_charg)` so repeated export lines (such as duplicate DE01 batch `2641D9-FR`) never double-count inventory.  
   * Keep `LABST` (usable), `INSME` (QA hold), `SPEME` (blocked/scrap), and `CONSIGNMENT`/`TURNKEY` EMS stock strictly segregated.  
   * Convert UoM to EA: `PCS` \-\> 1:1; `REEL` \-\> qty × BOM `Pack_Qty_Per_Reel` (e.g., 8 reels of TPS54331DR × 2,500 \= 20,000 EA).  
   * Normalize demand buckets to weekly burn: `PER_MONTH` \-\> qty ÷ 4.33; strip "/wk" text suffixes.  
   * Flatten nested EMS JSON (`sites[].inventory[]`) mapped by `linked_plant`, emitting silent lifecycle alerts (`NRND_NO_OFFICIAL_PCN`, `EOL_ANNOUNCED`) into Inbox automatically.  
4. **Data-Quality Quarantine & Delta Sync:**  
   * Never coerce `NULL`, `N/A`, or `#REF!` into 0\. Quarantine bad/missing cells as explicit `MISSING_PLANT_BURN` anomalies and trigger a blocking task for the plant planner.  
   * Compute diff against the prior snapshot; emit `PLANT_SYNC` ledger events only for changed metrics on affected active PCNs.

# **4\. Pillar 2 — PCN & Multimodal Input Ingestion Pipeline**

Suppliers and factories communicate through PDFs, forwarded .eml threads, WhatsApp exports, Slack messages, reel photos, and CCB call transcripts.

## **Required Processing Flow**

1. **Universal Inbox Landing & Content Classification:**  
   * Every uploaded, dropped, or forwarded artifact receives an immutable `object_id`, SHA-256 hash (to prevent duplicate uploads), channel tag, and timestamp.  
2. **OCR \+ Structured Extraction with Provenance:**  
   * PDFs and reel/label images pass through OCR/vision extraction; text, emails, and transcripts pass through schema-constrained LLM extraction.  
   * Every extracted field stores `{ value, confidence_0_to_1, verbatim_quote, source_file, page_or_line }`. Fields below confidence threshold (e.g., \< 0.85) are highlighted for mandatory human review.  
3. **Entity Resolution & Case Versioning:**  
   * Match extracted `(Supplier, Base MPN, PCN ID)` against Active PCNs and Plant Data BOMs.  
   * Route into 4 distinct outcomes:  
     * **Create New PCN folder:** Initial notification for unmapped component change.  
     * **Version/Amend Existing PCN:** Match existing PCN record (e.g., Amendment \#1 revising sample ETA \+3 weeks and LTB price \$4.62 \-\> \$4.85).  
     * **Attach Evidence to Original Files:** Supporting qualification reports, test logs, or photos.  
     * **Open Silent Lifecycle Alert:** Ingested from EMS or distributor feed without a formal manufacturer PCN.  
4. **Multi-Event Decomposition:**  
   * Informal channels like `whatsapp_floor_and_cm_export.txt` often pack unrelated operational facts into one dump (e.g., FlexTech DC 2640 confirmation \+ Pune Line 2 18.4% AOI failure \+ Stuttgart 650/wk burn).  
   * The extractor must split these into distinct proposed ledger events routed to their respective cases and plants for 1-click confirmation.

# **5\. Pillar 3 — Stakeholders, Org Directory & Asymmetric DoA Routing**

Hardcoded role lists break down across multi-plant enterprises where buyers, quality leads, and finance controllers have strict regional scopes, vacation schedules, and asymmetric spending vs write-off authority.

## **Required Org & Governance Mechanics**

1. **Directory Sync:**  
   * Ingest `employee_doa_matrix.csv` (or Workday/Okta/Azure AD) storing:  
     * `employee_id`  
     * `role`  
     * `primary_plants[]`  
     * `status` (`ACTIVE` \| `OOO_UNTIL_<date>`)  
     * `ooo_delegate_id`  
     * `ncnr_ltb_cap_usd`  
     * `eo_writeoff_cap_usd`  
     * `escalation_manager_id`  
     * `notify_channel`  
2. **Plant-Scoped Owner Resolution:**  
   * Resolve task owners by `(case_plant, required_role)`.  
   * If no active owner matches, assign explicitly to `Unassigned` and surface in Team & Pending with an immediate triage alert.  
3. **Automatic OOO Delegation:**  
   * Whenever a routed owner or approver has `status = OOO_UNTIL_<date>` (e.g., Rohan Nair \-\> Vikram Joshi; Klaus Muller \-\> Lena Weber), automatically assign the gate to `ooo_delegate_id` (if delegate cap suffices; otherwise escalate to `escalation_manager_id`) and log the delegation in the Forward-Only Event Ledger.  
4. **Asymmetric DoA Ladders & ASC 330 Separation:**  
   * **NCNR LTB Purchase Commitments:** Evaluated against `ncnr_ltb_cap_usd` (e.g., expanding ST-0841 LTB to 28.5k EA at \$4.85 \= \$138,225 exceeds Neha Verma's \$100,000 Finance Controller cap and auto-routes to Ananya Deshmukh, VP Operations & Finance, \$500,000 cap).  
   * **E\&O Scrap / Obsolescence Reserves:** Evaluated separately against `eo_writeoff_cap_usd` (ASC 330 permanent write-down accounting separation).  
   * **Separation Invariant:** Never bundle E\&O reserves into LTB purchase order totals to mask a write-off authorization breach.

# **6\. Pillar 4 — Forward-Only Event Ledger, Tasks & SLA Rule Engine**

Core Invariant: Zero time travel. History is append-only; current case state is a materialized projection over the event log.

## **Canonical Event Ledger Schema (PostgreSQL Append-Only Table)**

```
CREATE TABLE changeflow_event_ledger (
    event_id             VARCHAR(64) PRIMARY KEY,      -- UUID or sequential EVT-xx per case
    case_id              VARCHAR(64) NOT NULL,
    plant_code           VARCHAR(16),                  -- Nullable for case-wide events
    event_type           VARCHAR(32) NOT NULL,         -- EXTRACTION, INPUT_ADDED, FACT_LOCKED,
                                                       -- PLANT_SYNC, READING_PASS, READING_FAIL,
                                                       -- REALITY_UPDATE, EXTERNAL_REJECT,
                                                       -- APPROVAL_DECISION, APPROVAL_STALE,
                                                       -- TASK_ASSIGN, TASK_COMPLETE
    actor_id             VARCHAR(64) NOT NULL,
    actor_role           VARCHAR(32) NOT NULL,
    source_channel       VARCHAR(32) NOT NULL,
    source_object_id     VARCHAR(128),
    payload_json         JSONB NOT NULL,               -- e.g. {"delta_weeks": 3, "new_unit_price_usd": 4.85}
    supersedes_event_id  VARCHAR(64),                  -- Pointer to prior fact replaced going forward
    ripple_summary       TEXT,                         -- Materialized downstream impact summary
    created_at           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Database role privileges: strictly append-only
REVOKE UPDATE, DELETE, TRUNCATE ON changeflow_event_ledger FROM changeflow_app_user;
GRANT INSERT, SELECT ON changeflow_event_ledger FROM changeflow_app_user;
```

## **Declarative Rule Engine (`task_templates_and_sla_rules.json`)**

On every committed event, the engine evaluates declarative transition rules:

1. **Scoped Stale-Approval Invalidation:**  
   * A `SCHEDULE_SLIP` with `delta_weeks > 0` invalidates only downstream `LTB_PO` and `HOLD_LETTER` approvals (marking them `STALE` with the triggering `event_id`).  
   * Completed Engineering or Warehouse quarantine approvals remain intact.  
2. **Isolated Branch Spawning:**  
   * A `READING_FAIL` (e.g., AOI 18.4% \> 0.5% threshold) invalidates `PRODUCTION_RELEASE` and spawns a Blocking SMT remediation task (24h SLA / 48h escalation).  
   * Purchasing and Quality PPAP approval branches remain isolated and unblocked.  
3. **SLA Timers & Auto-Escalation:**  
   * A background scheduler tracks `sla_hours`. Upon expiration, it triggers automated alerts via `notify_channel`.  
   * Upon reaching `escalate_after_hours`, it automatically CCs `escalation_manager_id` and appends an `ESCALATION` event to the ledger.

# **7\. Pillar 5 — AI / Agentic Layer & Deterministic Guardrails**

Production reliability in manufacturing requires a hard wall between probabilistic LLM capabilities and deterministic business logic:

| Responsibility | Owner | Guardrail / Verification Rule |
| :---- | :---- | :---- |
| Parsing emails, PDFs, WhatsApp, CCB transcripts into candidate JSON | LLM / Vision Extractor | Must return field-level confidence and verbatim source quotes; outputs enter staging as Proposed Events—never auto-committed without human confirmation (or explicit high-confidence auto-file policy for non-financial evidence). |
| Stock cover, negative float, UoM conversion, FX math, DoA tier routing, MES end \= start \- 1 | Deterministic Application Code | Unit-tested pure functions; zero LLM arithmetic. |
| Grounded Copilot Q\&A ("What changed?", "Why is APR-02 stale?", "Who needs to sign \$138k?") | RAG / Tool-Calling LLM over Ledger \+ Playbooks | Must cite exact EVT-xx IDs, file names, and employee/playbook rules; refuses to speculate when a field is NULL or missing. |
| Drafting supplier Hold Letters, OEM SREA emails, and CCB summaries | LLM Drafting Assistant | Generated strictly from verified case state; human reviews and sends. |

# **8\. Stress-Test Acceptance Matrix (`changeflow_messy_realworld_datapack.zip`)**

Every production ingestion PR must pass automated regression tests against all 10 files in `changeflow_messy_realworld_datapack.zip`:

| File | Seeded Real-World Trap | Required Production Behavior (Pass Criteria) |
| :---- | :---- | :---- |
| `sap_mard_stock_export_raw.csv` | 2 SAP banner lines; duplicate DE01 batch; REEL vs EA/PCS; TR/-TRAY suffixes; QA01/SCRP locations | Skips banner lines; deduplicates DE01 2641D9-FR; maps all STM32F407VGT6 variants to IPN-10042; converts 8 REEL TPS54331DR \-\> 20,000 EA; keeps IN01 usable=14,200, QA=4,200, Scrap=310 separate. |
| `sap_ekpo_open_pos_messy.csv` | Mixed dates (18/04/2027, 04/25/2027, 15-May-2027); USD & EUR; NCNR flags | Parses all 4 date formats to ISO YYYY-MM-DD; converts EUR POs using batch FX rate; flags NCNR OPEN\_AT\_RISK POs on active PCNs. |
| `mrp_rolling_forecast_dirty.csv` | PER\_MONTH (6,500) vs PER\_WEEK; NULL (DE01); \#REF\! (IN02); N/A (MX01) | Converts IN02 6,500/mo \-\> \~1,501/wk; quarantines NULL/\#REF\!/N/A without zeroing; spawns MISSING\_PLANT\_BURN tasks. |
| `arena_bom_aml_where_used.csv` | Primary vs ALT\_QUALIFIED vs ALT\_UNQUALIFIED; pack-per-reel; multi-OEM revenue | Supplies pack-per-reel lookup; sums \$25.11M exposure for IPN-10042 across Tata EV, Bosch, Mahindra; surfaces qualified alternate MP1584EN-LF-Z for IPN-10088. |
| `flextech_ems_consignment_feed.json` | Nested JSON; CONSIGNMENT vs TURNKEY; NRND\_NO\_OFFICIAL\_PCN | Flattens sites\[\].inventory\[\]; keeps CM stock separate from plant usable; auto-creates Silent NRND alert in Inbox for TPS54331DR. |
| `pcn_email_messy_amendment.eml` | Amendment \#1 to existing PCN-2026-ST-0841 (+3w delay, \$4.62-\>\$4.85 \> 20k EA) | Matches existing ST-0841 (no duplicate PCN); proposes SCHEDULE\_SLIP (+3w) \+ price update; flags APR-02 STALE. |
| `whatsapp_floor_and_cm_export.txt` | 3 unrelated operational events in one chat export | Splits into 3 separate proposed events: (1) CM DC 2640 verified, (2) AOI 18.4% READING\_FAIL \-\> Arjun, (3) DE01 burn=650/wk \-\> closes NULL burn task. |
| `ccb_call_transcript_noisy.txt` | \$138,225 LTB (\> \$100k Controller cap); ASC 330 E\&O separation; Tata EV PFMEA rejection | Routes LTB approval to VP Ops & Finance (Ananya Deshmukh); keeps \$17,556 E\&O in separate gate; opens PFMEA remediation task for Priya without halting Purchasing. |
| `employee_doa_matrix.csv` | Rohan Nair OOO \-\> Vikram Joshi; Klaus Muller OOO \-\> Lena Weber; asymmetric caps | Auto-delegates OOO assignments with ledger trace; enforces NCNR vs E\&O caps independently. |
| `task_templates_and_sla_rules.json` | Declarative event-to-ripple & SLA rules | Evaluates rules deterministically on every committed ledger event; schedules reminders & manager escalations. |

# **9\. Phased Production Rollout Roadmap**

* **Phase 1 (Weeks 1–3) — Append-Only Ledger & Plant Data Pipeline:**  
  * Deploy PostgreSQL immutable event store with restricted role privileges (`INSERT`, `SELECT` only).  
  * Build the 4-stage Plant Data normalizer, deduplicator, and quarantine service.  
  * Validate automated regression harness across all 5 `plant_data/` stress-test files.  
* **Phase 2 (Weeks 4–6) — Multimodal Intake, DoA Directory & Rule Engine:**  
  * Implement OCR \+ schema-constrained LLM extraction with confidence scores and provenance pointers.  
  * Ingest `employee_doa_matrix.csv` to support plant-scoped routing, automated OOO delegation, and asymmetric approval caps.  
  * Activate `task_templates_and_sla_rules.json` declarative engine, background SLA monitors, and scoped invalidation.  
* **Phase 3 (Weeks 7–10) — Live ERP/PLM/MES Connectors & External Portals:**  
  * Replace static CSV/JSON uploads with scheduled delta connectors for SAP, Arena PLM, and FlexTech EMS feeds.  
  * Deploy grounded Copilot Q\&A with strict EVT-xx and file citation constraints.  
  * Provision secure, token-scoped supplier and OEM upload portals feeding directly into the Universal Inbox.

