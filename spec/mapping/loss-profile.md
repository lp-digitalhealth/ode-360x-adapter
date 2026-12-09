# Dental loss profile

Inbound medical content bridges cleanly. **Outbound dental content has no structured
C-CDA slot** and must be rendered as flagged narrative with an emitted loss note —
never dropped. This asymmetry is the argument for ODE Native end-to-end.

| Dental data | ODE Native | On the 360X bridge |
|---|---|---|
| CDT procedures (`http://www.ada.org/cdt`) | Procedure.code | narrative only |
| Tooth numbering (Universal / FDI ISO 3950) | bodySite (ODE ext.) | narrative only |
| Periodontal observations | ODE perio Observation | narrative only |
| Dental diagnoses (SNODENT) | Condition.code | narrative only |
| Radiographs / images | DocumentReference (ARex content entry) / Media | embedded or linked attachment; manifest, digest and retrieval metadata reduced to a loss note (see `attachments.md`) |
| Billing rail (`ODEBillingRail`) | extension on ServiceRequest / Claim / Task | **does not travel in 360X v2**; loss-noted outbound, lossless on FHIR |
| Coverage and inextricable linkage (`ODEInextricableLinkage`) | Coverage, extension | **does not travel in 360X v2**; loss-noted outbound, lossless on FHIR |
| Claims (`Claim`, `$submit`) | ODE claims profiles | **not bridged**: 837 generation is a separate translator, not 360X |

Conformance: an implementation MUST record untranslatable dental content as
narrative/attachment and emit a loss note; dropping it is non-conformant.
