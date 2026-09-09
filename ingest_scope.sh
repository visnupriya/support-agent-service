#!/bin/bash
# Ingests the "Toxicology Orders - Change Requests" scope doc (V1.3, 18 Dec 2025)
# into the support agent's knowledge base for CLIENT_ID, one source per section.
#
# Usage:
#   export JWT_SECRET=your-admin-key
#   export API_BASE=http://localhost:8001
#   export CLIENT_ID=vtoxportal-web
#   ./ingest_scope.sh

set -euo pipefail

API_BASE="${API_BASE:-http://localhost:8001}"
CLIENT_ID="${CLIENT_ID:-vtoxportal-web}"

ingest() {
  local source="$1"
  local content="$2"
  echo "Ingesting: $source"
  local payload
  payload=$(SOURCE="$source" CONTENT="$content" python3 -c '
import json, os
print(json.dumps({"source": os.environ["SOURCE"], "content": os.environ["CONTENT"]}))
')
  curl -s -X POST "$API_BASE/v1/admin/clients/$CLIENT_ID/knowledge" \
    -H "X-Admin-Key: $JWT_SECRET" \
    -H "Content-Type: application/json" \
    --data-binary "$payload"
  echo ""
}

ingest "scope-overview" "$(cat <<'EOF'
This document covers the Toxicology Orders - Change Requests for the Valley Medical Toxicology Orders Web Portal, developed by Spritle Software (version 1.3, dated 18 December 2025).

Scope of Work: This Change Request resolves compliance gaps identified by Blue Cross Blue Shield (BCBS) and aligns Valley Medical Laboratory's Urine Drug Testing (UDT) process with CMS LCD L39611 and regulatory standards. The project enhances the Lab Orders Portal by adding new patient fields with audit tracking, improving logging for inconsistencies, and restructuring workflows into three order types: Screening, Definitive, and Screening with Reflex. Each order type includes medical necessity validation, frequency controls, and randomized HID testing for insured patients.

Functional Users of the system: Super admin, Admin, Provider, Counselor, Technician.
EOF
)"

ingest "dashboard-requirements" "$(cat <<'EOF'
Dashboard Requirements — all dashboards (Admin, Provider, Counsellor, Technician) show summary widgets for Total Lab orders, Inconsistent reports, and Not Viewed orders, plus a tool panel with advanced filter/sorting.

Admin dashboard: side navigation with Users, Patients, Sample collection, Lab orders, Audit logs. Table view shows Accession number, Patient with DOB, Status, Collection Date, Center, Service, Inconsistency Alerts, and Viewed Status. Clicking "Track (Who Saw Lab Results)" shows only the most recently viewed user; full history is in audit logs. Admins can override view status by marking an order Unviewed — this resets the Viewed flag, is logged only in the audit log (not the view log), and returns the order to "Not Viewed" for Providers/Counselors. Every "Viewed" action by Providers/Counselors is logged with timestamp and user details, even repeat views. Each lab order row has a three-dot menu with View details, View reports, Download PDF.

Provider dashboard: navigation with Users, Patients, Sample collection, Lab order. Same table fields as Admin minus Users/Audit logs. Viewed Status uses display logic: highlighted (active) if viewed by the assigned provider, grayed out (inactive) if not.

Counsellor dashboard: navigation with Patients, Sample collection, Lab order. Same viewed/not-viewed highlight logic, scoped to the counsellor's own views.

Technicians dashboard: navigation with Patients, Sample collection, Lab order. Same summary widgets and table view as the others (no viewed-status highlighting mentioned for technicians).
EOF
)"

ingest "system-changes-patient-and-panels" "$(cat <<'EOF'
Patient profile changes: a new "Admission Date" field is added (displayed in the Patient Full Report Download for compliance visibility), plus a manually-entered Medical Record Number (MRN).

Last Inconsistent Report field: added to the patient profile, displayed in the Patient Full Report, with an audit log of inconsistencies.

Order Request field: Order Request Date is entered manually; the requester field is a dropdown listing all users.

Panel Creation & Justification Setup: when creating a new lab panel, the user can enable Justifications — if enabled, the panel requires a justification whenever ordered, and the user can add, update, or remove justification reasons before saving the panel. Workflow: Create Panel → Enable Justifications → Add/Update/Remove Justifications → Save Panel. At order time: Create Order → Select Panels → if the panel has justifications, select one from a dropdown → Save Order.

Panel Creation With Frequency Rules: the user can enable frequency restrictions on a panel, specifying a time window and the max number of times the test can be performed within that duration, then save. The Super Admin can modify business frequency rules for order types in the backend based on insurance policy requirements. Panel creation with frequency workflow: Create Panel → Enable Frequency Rules → Add duration in days → Add test count → Add subsequent frequency rules with duration and count → Save Panel → Audit log.

Order creation with frequency validation: Create Order → Select Panels → if panel has frequency rules → Validate Frequency rules → if validation fails, add an alternative test code to replace the blocked test → Save Order and audit log; if it succeeds, Save Order and audit log directly.
EOF
)"

ingest "hid-randomizer-and-frequency-rules" "$(cat <<'EOF'
Randomizer for HID Testing (to be defined by client): HID testing is randomly applied only to Definitive and Screening with Reflex orders. HID test codes are provided by the client and configured in the system. Randomization rules (backend logic): HID frequency must be adjustable (e.g. every 2nd or 3rd order); HID cannot be applied to two Screening orders within 10 days for the same patient; there's an option to limit HID testing to a percentage of total orders; randomization must be patient-specific, not global; a randomized selection method (e.g. a weighted "digital coin flip") may be used to hit the target percentage.

Frequency Rules & Order Management — Definitive Orders: must follow rolling period rules. Frequency is calculated from Admission Date (initial testing), Last Positive Result (whichever is more recent), or Collection Date (applied during validation). If a patient has reached the limit, the system blocks the order, displays a warning, and logs the attempt for audit. If the maximum limit is reached, Screening with Reflex orders are queued and only created once the patient becomes eligible after the Abstinence Period.

Frequency Rules Enforcement table (for Insurance Orders): Abstinence Period 0–30 days → max 1 test per 7 days. 30–90 days → max 3 tests per 30 days. >90 days → max 3 tests per 90 days.

Screening with Reflex Orders: starts as a standard screening (presumptive) test. If inconsistencies are found in the screening results, the same order automatically escalates into a definitive confirmatory test for only the inconsistent analyses — no new sample or order ID is required. Both screening and definitive results appear in a single combined PDF report. LabLynx automatically triggers definitive testing for inconsistent analytes using a mapping list, without requiring provider approval, and returns a single PDF (screening + definitive results), discrete inconsistency data for system logging, and any justification text in the final report. No drug class count restrictions apply. Business rules: the order remains under the same Order ID, results must be visible to all authorized users, inconsistent orders must be clearly flagged, and must appear in the PDF report under the analyte name.
EOF
)"

ingest "out-of-scope-exclusions" "$(cat <<'EOF'
Out-of-Scope / Exclusions for this change request — the following are NOT included in the current implementation:
- Modifications to LabLynx's internal LIS architecture or its proprietary result-processing engine
- A full redesign of the Portal interface
- Direct submission or liaison with CMS, DHS, or BCBS for policy validation
- Enhancements related to insurance claim generation, CPT coding, or reimbursement workflows (this scope covers order management and compliance validation only, not downstream billing)
- Development of new third-party integrations outside the existing valleyMed Portal–LabLynx interface
- Manual or historical data migration for legacy patient or order records
- Updates to clinical policies or procedures
- Training of non-Valley Medical staff or external providers (only system documentation and internal user training are included)
- Creation of custom dashboards or advanced analytics not directly related to compliance reporting
- Server, network, or hosting environment upgrades not directly tied to development
- A separate mobile application or mobile-specific feature development
- Changes to database servers, OS configurations, or middleware beyond what's required for feature deployment
- Performance tuning or optimization outside the defined frequency and order management enhancements
- Integration with external EHR systems for automated order imports
EOF
)"

echo "Done. Check total chunk count with:"
echo "curl -s $API_BASE/v1/admin/clients/$CLIENT_ID/knowledge -H \"X-Admin-Key: \$JWT_SECRET\""
