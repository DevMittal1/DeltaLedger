# ChangeFlow Real-World Messy Data Pack

This archive contains 10 realistic, intentionally messy files designed to stress-test ChangeFlow across Plant Data, PCN Inputs, Stakeholders/DoA, and Task/SLA Rules.

## Intentional Real-World Traps Seeded
1. `plant_data/sap_mard_stock_export_raw.csv`:
   - 2 non-table SAP header/banner lines before the CSV columns.
   - Duplicate row for `DE01` (`2641D9-FR`).
   - Mixed units (`EA`, `PCS`, `REEL` — where 1 REEL of `TPS54331DR` = 2,500 EA per `arena_bom_aml_where_used.csv`).
   - Packaging suffix drift (`STM32F407VGT6TR`, `STM32F407VGT6`, `STM32F407VGT6-TRAY`).
   - Separate storage locations (`WH01`/`WH02` usable vs `QA01` QA hold vs `SCRP` blocked).
2. `plant_data/sap_ekpo_open_pos_messy.csv`:
   - Mixed date formats (`18/04/2027`, `2027-03-05`, `04/25/2027`, `15-May-2027`).
   - Mixed currencies (`USD`, `EUR`) and distributor vs direct supplier names.
3. `plant_data/mrp_rolling_forecast_dirty.csv`:
   - Mixed time buckets (`PER_WEEK` vs `PER_MONTH`), `NULL`, `N/A`, and `#REF!` Excel formula errors.
4. `plant_data/arena_bom_aml_where_used.csv`:
   - Primary vs Qualified Alternate vs Unqualified Alternate MPNs, pack-per-reel conversion factors, and multi-OEM revenue exposure.
5. `plant_data/flextech_ems_consignment_feed.json`:
   - Nested JSON structure (not a flat array) with `CONSIGNMENT` vs `TURNKEY` ownership and a silent `NRND_NO_OFFICIAL_PCN` alert.
6. `pcn_inputs/pcn_email_messy_amendment.eml`:
   - Amendment #1 to an existing PCN (`PCN-2026-ST-0841`) with +3w delay and tiered price hike ($4.62 -> $4.85).
7. `pcn_inputs/whatsapp_floor_and_cm_export.txt`:
   - Multi-topic informal chat containing 3 distinct events (CM DC confirmation, AOI 18.4% failure, Stuttgart 650/wk burn).
8. `pcn_inputs/ccb_call_transcript_noisy.txt`:
   - Verbal Finance DoA breach ($138,225 > $100k Controller cap), ASC 330 E&O separation rule, and OEM PFMEA rejection.
9. `stakeholders/employee_doa_matrix.csv`:
   - Out-of-office delegates (`Rohan Nair` OOO -> `Vikram Joshi`; `Klaus Muller` OOO -> `Lena Weber`) and asymmetric NCNR vs E&O caps.
10. `tasks_and_sla/task_templates_and_sla_rules.json`:
    - Declarative forward-ripple rules mapping events to stale approvals, task spawns, and SLA escalations.
