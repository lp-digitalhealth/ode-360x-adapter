# Dental loss profile

Inbound medical content bridges cleanly. **Outbound dental content has no structured
C-CDA slot** and must be rendered as flagged narrative with an emitted loss note —
never dropped. This asymmetry is the argument for ODE Native end-to-end.

| Dental data | ODE Native | On the 360X bridge |
|---|---|---|
| CDT procedures (`http://www.ada.org/cdt`) | Procedure.code | narrative only |
| Tooth numbering (Universal / FDI ISO 3950) | bodySite.coding (Universal) | narrative only |
| Periodontal observations | ODE perio Observation | narrative only |
| Dental diagnoses | Condition.code: text, SNOMED CT optional | narrative only |
| A code whose system is not known | text only, never labelled as another system | narrative, and a loss note names the code |
| Radiographs / images | DocumentReference (ARex content entry) / Media | embedded or linked attachment; manifest, digest and retrieval metadata reduced to a loss note (see `attachments.md`) |
| Billing rail (`ODEBillingRail`) | extension on ServiceRequest / Claim / Task | **does not travel in 360X v2**; loss-noted outbound, lossless on FHIR |
| Coverage and inextricable linkage (`ODEInextricableLinkage`) | Coverage, extension | **does not travel in 360X v2**; loss-noted outbound, lossless on FHIR |
| Claims (`Claim`, `$submit`) | ODE claims profiles | **not bridged**: 837 generation is a separate translator, not 360X |

## What the doctor reads

The answer (PCC-57, PCC-59) is text. Every result becomes one line, and these rules hold:

| The dental side sends | The doctor reads |
|---|---|
| A procedure that was not done, is planned, not finished or stopped | The same line with `NOT DONE:`, `PLANNED, NOT DONE YET:`, `STARTED, NOT FINISHED:` or `STOPPED BEFORE THE END:` in front, and the reason |
| A problem that is over or ruled out | `RESOLVED:` or `RULED OUT:` in front. The same for a stopped drug and a withdrawn plan |
| A finding that is "no" or "absent" | `Suppuration = no`. Without a value: `no value given`, and a loss note |
| Date, tooth, outcome, dose, reaction, notes | On the same line |
| Anything marked "entered in error" | Nothing, and no file of it. A loss note says so |
| A modifier extension | Nothing of that resource, and a loss note: the bridge cannot know what it changes |
| Another extension, or a reference without a name | A loss note names it |
| A drug that stands in a resource of its own | Its name, on the line of the request that points to it. Without a request: a loss note |
| A report as a file | An attachment. A document that was replaced by a newer one is marked |
| A status that is not one of FHIR's codes | The sender's own words, in front |
| No result at all | "Referral completed." or "The referral is still open.", and a loss note |
| A result about another patient than the referral's | Refused: nothing is sent. If the bridge can not compare, a loss note says so |

Conformance: an implementation MUST record untranslatable dental content as
narrative/attachment and emit a loss note; dropping it is non-conformant.
