# 360X transactions and messages

The table the bridge follows (`python/ode_adapter/hl7v2.py` `EVENTS`, `state_machine.py`). It
follows IHE PCC 360X Rev. 1.2 (2021-04-14), as set out in "What 360X requires" of the kidney
referral sprint plan. What each message means in FHIR is in
[360x-cow-crosswalk.md](360x-cow-crosswalk.md).

The **initiator** places the referral, the **recipient** answers it. Either can be the medical
side or the dental side.

| What happened | Transaction | Message (MSH-9) | ORC-1 | ORC-5 | From | Document |
|---|---|---|---|---|---|---|
| Referral request | `PCC-55` | `OMG^O19^OMG_O19` | `NW` | | initiator | Referral Note |
| First answer: accept | `PCC-55` | `OSU^O51^OSU_O51` | `OK` | `IP` | recipient | |
| First answer: decline | `PCC-55` | `OSU^O51^OSU_O51` | `UA` | `CA` | recipient | |
| Decline after an accept | `PCC-56` | `OSU^O51^OSU_O51` | `UA` | `CA` | recipient | |
| Interim result | `PCC-59` | `OSU^O51^OSU_O51` | `SC` | `A` | recipient | Consultation Note |
| Outcome | `PCC-57` | `OSU^O51^OSU_O51` | `SC` | `CM` | recipient | Consultation Note |
| Request to cancel | `PCC-58` | `OSU^O51^OSU_O51` | `CA` | `CA` | initiator | |
| Cancellation confirmed | `PCC-58` | `OSU^O51^OSU_O51` | `CR` | `CA` | recipient | |
| Appointment booked | `PCC-60` | `SIU^S12^SIU_S12` | | | recipient | |
| Appointment moved | `PCC-60` | `SIU^S13^SIU_S12` | | | recipient | |
| Appointment cancelled | `PCC-60` | `SIU^S15^SIU_S12` | | | recipient | |
| Patient did not come | `PCC-61` | `SIU^S26^SIU_S12` | | | recipient | |

Rules for every message:

- **The message decides.** The bridge reads what happened from the message, not from the
  transaction label on the envelope.
- **Referral id:** number and assigning authority, `REF-1^^2.999.1^ISO`, in `ORC-2` and `OBR-2`;
  in `SCH-26` for an appointment. It is always the initiator's id.
- **Patient:** the initiator's patient number, with its authority, in `PID-3`.
- **Ordering provider (`ORC-12`):** only in the request and the request to cancel.
- **Reason (`ORC-16`):** in words, in a decline and a request to cancel.
- **Request:** the reason for referral in `OBR-31`, the date to be seen by in `TQ1-8`.
  A word such as "urgent" is never sent as a priority, in either direction: the date says how soon.
- **Appointment:** the same id in `SCH-2` in every message about it; the time in `TQ1-7`, in UTC.
  The bridge refuses a time without a time zone.
- **Cancelling takes two messages.** Nothing is cancelled until the recipient confirms. The
  recipient may also carry on; 360X has no message for that.

The tests compare the bridge's messages field by field with the reference messages in
`ohia-test-data`, `2026-CMS-Connectathon/360x/` (`python/tests/test_360x_messages.py`).

**Python only.** The .NET version still builds the older, incorrect messages; the Java version builds none.
Both are out of scope (owner decision, December 2026).
