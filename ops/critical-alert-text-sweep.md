# Critical alert messages that do not carry "NAME (code)" (T-1220 sweep list)

**What this is.** The Critical rules in `grafana/provisioning/alerting/local-critical-log-alerts.yaml` read the alert code from the
message text, in the shape `NAME (code)` (for example `SETTLEMENT_CARD_FEE_MODE_HOLD_FAILED (7308): ...`). Core 3.0.0-dev.7 and
later no longer send `EventId_Id` to Loki, so a Critical whose text lacks that shape arrives with no code: the rules still send
it to its block (by the logging class), but the alert says **CODE MISSING**. Every row below is such a call. **Each service fixes
its own rows at its next re-pin**, by putting `NAME (code)` at the start of the message text; nothing here needs a rule change.

**What it covers.** Every Critical / Fatal alert-class log call in NOC 74xx, Hub.Libraries 73xx, Coop 75xx (and the Coop's 73xx
calls), Hub 76xx and DSP 77xx. A call counts as shaped only when its message template holds the name and the number together.
Of the calls found, one is shaped (the 7308 hold-failure text in Hub.Libraries PR #95); the rest are listed.

**Read from:** G1.Hub.Libraries `origin/fix/t1220-hl-7307-hold-failure-alert` (PR #95, head 7a0e18d); G1.Merchant.Coop
`378a1722` (branch `feat/t1220-coop-erased-notice-flag`, which adds 7529 and 7530); G1.Merchant.Hub, G1.Noc.Global, G1.Dsp and
G1.Dsp.Coop at `origin/main`, on 20 Dec 2026. Line numbers are from those commits and move as the services change.

**Regenerate** (needs a clone of each repo under `--repos-dir`; `--markdown` writes this table, without it the script prints every call, shaped or not):

```
python3 ops/sweep-critical-alert-texts.py --markdown --repos-dir /home/hitchhiker/repos \
  G1.Hub.Libraries=origin/fix/t1220-hl-7307-hold-failure-alert G1.Merchant.Coop=378a1722 G1.Merchant.Hub=origin/main \
  G1.Noc.Global=origin/main G1.Dsp=origin/main G1.Dsp.Coop=origin/main > ops/critical-alert-text-sweep.md
```
(The header above is added by hand.) Where a call's code is chosen at run time (`fallbackEvent`, the DSP pricing `eventId`), the Code column lists the codes it can take.

**Two things to know before fixing a row.** (1) `MerchantCoopDocumentService` logs both 7307 (73xx) and 7515 (75xx), so no rule can
place it by class: until its text carries the code, its alert lands in "CRITICAL other". (2) The NOC has its own
`G1.Payments.Services.Payouts.PayoutExecutionService`; the 73xx rule names HL's class by its full name, so the NOC one is not mistaken for it.

73 Critical call(s) in the 73xx-77xx services; 1 carry "NAME (code)" in their text; 72 do not.

| Block | Code | Repo | File:line | Class (Loki scope) | `NAME (code)` in the text? | The text shows |
|---|---|---|---|---|---|---|
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Hub.Libraries | `G1.Hub.Payments/Lines/MonthlyMinimumService.cs:242` | `MonthlyMinimumService` | **no** | no code, no name |
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Hub.Libraries | `G1.Hub.Payments/Lines/MonthlyMinimumService.cs:251` | `MonthlyMinimumService` | **no** | no code, no name |
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Hub.Libraries | `G1.Hub.Payments/Lines/MonthlyMinimumService.cs:261` | `MonthlyMinimumService` | **no** | no code, no name |
| 73xx | 7301 SETTLEMENT_SPLIT_ABANDONED | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:99` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7303 SETTLEMENT_SPLITS_BEFORE_SWITCH | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:107` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7302 COOP_BOOKS_GAP | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:115` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7304 RECIPIENT_OWES | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:125` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7305 PAYOUT_REVERSED | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:133` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:143` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:151` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:157` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Hub.Libraries | `G1.Hub.Payments/Splits/ISettlementAlerts.cs:165` | `LoggingSettlementAlerts` | **no** | no code, no name |
| 73xx | 7305 PAYOUT_REVERSED or 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Tasks/PayoutExecutionService.cs:549` | `PayoutExecutionService` | **no** | no code, no name |
| 73xx | 7305 PAYOUT_REVERSED or 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Tasks/PayoutExecutionService.cs:602` | `PayoutExecutionService` | **no** | no code, no name |
| 73xx | 7305 PAYOUT_REVERSED or 7306 PAYOUT_HELD | G1.Hub.Libraries | `G1.Hub.Payments/Tasks/PayoutExecutionService.cs:625` | `PayoutExecutionService` | **no** | no code, no name |
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Documents/MerchantCoopDocumentService.cs:1343` | `MerchantCoopDocumentService` | **no** | no code, no name |
| 73xx | 7307 SETTLEMENT_CARD_FEE_MODE_MISSING | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/RefundProcessor.cs:766` | `RefundProcessor` | **no** | no code, no name |
| 74xx | 7401 NOC_DUPLICATE_PAYMENT | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:104` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7402 NOC_PAYMENT_AMOUNT_REFUSED | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:112` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7403 NOC_BOOKS_GAP | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:120` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7404 NOC_REFUND_FAILED | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:129` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7405 NOC_REFUND_NOTICE_NOT_TAKEN | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:139` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7405 NOC_REFUND_NOTICE_NOT_TAKEN | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:145` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7406 NOC_REFUND_FAILED_AFTER_NOTICE | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:155` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7407 NOC_STRIPE_CATCHUP_HELD | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:163` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7408 NOC_PAYMENT_RESULT_HELD | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:171` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7409 NOC_PAYMENT_RESULT_GIVEN_UP | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:180` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7411 NOC_ERASURE_STRIPE_METADATA_FAILED | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:199` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7412 NOC_ERASURE_STRIPE_CUSTOMER_SCRUB_FAILED | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:209` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 74xx | 7412 NOC_ERASURE_STRIPE_CUSTOMER_SCRUB_FAILED | G1.Noc.Global | `G1.Payments/Records/INocMoneyAlerts.cs:215` | `LoggingNocMoneyAlerts` | **no** | no code, no name |
| 75xx | 7529 COOP_MONGO_NOT_REPLICA_SET | G1.Merchant.Coop | `G1.Merchant.Coop.Web/Services/MongoReplicaSetStartupCheck.cs:49` | `MongoReplicaSetStartupCheck` | **no** | the name only: `COOP_MONGO_NOT_REPLICA_SET` |
| 75xx | 7515 COOP_PAYOUT_STATEMENT_FAILED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Documents/MerchantCoopDocumentService.cs:523` | `MerchantCoopDocumentService` | **no** | no code, no name |
| 75xx | 7530 COOP_ERASURE_ORDER_WRITE_FAILED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Erasure/CoopCustomerErasureService.cs:318` | `CoopCustomerErasureService` | **no** | the name only: `COOP_ERASURE_ORDER_WRITE_FAILED` |
| 75xx | 7501 COOP_CANCELED_RESULT_FOR_SETTLED_ORDER | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:171` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7502 COOP_PAID_RESULT_NOT_SETTLED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:179` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7503 COOP_PAID_RESULT_REFUSED_BY_HUB | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:187` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7504 COOP_PARTIAL_REFUND_NEEDS_LINES | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:195` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7505 COOP_PAID_RESULT_FORWARD_PENDING | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:205` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7505 COOP_PAID_RESULT_FORWARD_PENDING | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:211` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7506 COOP_REFUND_ASK_REFUSED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:220` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7507 COOP_REFUND_FORWARD_REFUSED_BY_HUB | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:228` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7509 COOP_REFUND_ASK_OWED_TOO_LONG | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:255` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7509 COOP_REFUND_ASK_OWED_TOO_LONG | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:261` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7510 COOP_DISCOVERY_SIGNING_FAILED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:270` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7513 COOP_REFUND_CURRENCY_MISMATCH | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:278` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7514 COOP_REFUND_NOTICE_UNUSABLE | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:287` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7514 COOP_REFUND_NOTICE_UNUSABLE | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:291` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7514 COOP_REFUND_NOTICE_UNUSABLE | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:295` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7514 COOP_REFUND_NOTICE_UNUSABLE | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:299` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7514 COOP_REFUND_NOTICE_UNUSABLE | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:303` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7515 COOP_PAYOUT_STATEMENT_FAILED | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:311` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7516 COOP_REFUND_FORWARD_REFUSED_BY_DSP | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:319` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7517 COOP_DSP_REFUND_FORWARD_PENDING | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:327` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7518 COOP_STRIPE_FEE_BELOW_CARD_FEE_LINES | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:335` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 75xx | 7520 COOP_ERASURE_CARRY_GAVE_UP | G1.Merchant.Coop | `G1.Merchant.Coop/Services/Payments/ICoopMoneyAlerts.cs:343` | `LoggingCoopMoneyAlerts` | **no** | no code, no name |
| 76xx | 7608 HUB_ERASED_ORDER_DOCUMENT_HELD | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/Documents/RestaurantDocumentService.cs:1517` | `RestaurantDocumentService` | **no** | the name only: `ORDER_CUSTOMER_ERASED_NO_ORIGINAL_DOCUMENT` |
| 76xx | 7605 HUB_DOCUMENT_CURRENCY_INVALID | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/Documents/RestaurantDocumentService.cs:1856` | `RestaurantDocumentService` | **no** | no code, no name |
| 76xx | 7607 HUB_ERASURE_ONWARD_GAVE_UP | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/Erasure/IHubErasureAlerts.cs:42` | `LoggingHubErasureAlerts` | **no** | no code, no name |
| 76xx | 7601 HUB_COOP_ORDER_NOTICE_FAILING | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/MerchantCoop/Services/CoopOrderNotificationWorker.cs:169` | `CoopOrderNotificationWorker` | **no** | no code, no name |
| 76xx | 7601 HUB_COOP_ORDER_NOTICE_FAILING | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/MerchantCoop/Services/IHubCoopNoticeAlerts.cs:36` | `LoggingHubCoopNoticeAlerts` | **no** | no code, no name |
| 76xx | 7604 HUB_PAYMENT_RECORD_UNVERIFIED | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/Payments/Services/PendingPaymentCheckGuard.cs:46` | `PendingPaymentCheckGuard` | **no** | no code, no name |
| 76xx | 7603 HUB_PENDING_PAYMENT_UNRESOLVED | G1.Merchant.Hub | `G1.Merchant.Hub/Domains/Payments/Services/PendingPaymentCheckGuard.cs:63` | `PendingPaymentCheckGuard` | **no** | no code, no name |
| 77xx | 7702 DSP_PLATFORM_PERCENTAGE_INVALID or 7703 DSP_PLATFORM_MINIMUM_FEE_INVALID or 7701 DSP_PLATFORM_FIXED_FEE_INVALID | G1.Dsp | `G1.Dsp/Domains/Dispatch/Providers/Pricing/IPlatformPricingAlerts.cs:67` | `LoggingPlatformPricingAlerts` | **no** | no code, no name |
| 77xx | 7704 DSP_PLATFORM_FEE_NOT_CHARGED | G1.Dsp | `G1.Dsp/Domains/Dispatch/Providers/Pricing/IPlatformPricingAlerts.cs:81` | `LoggingPlatformPricingAlerts` | **no** | no code, no name |
| 77xx | 7702 DSP_PLATFORM_PERCENTAGE_INVALID or 7703 DSP_PLATFORM_MINIMUM_FEE_INVALID or 7701 DSP_PLATFORM_FIXED_FEE_INVALID | G1.Dsp | `G1.Dsp/Domains/Dispatch/Providers/Pricing/PlatformPriceProvider.cs:564` | `PlatformPriceProvider` | **no** | no code, no name |
| 77xx | 7704 DSP_PLATFORM_FEE_NOT_CHARGED | G1.Dsp | `G1.Dsp/Domains/Dispatch/Providers/Pricing/PlatformPriceProvider.cs:604` | `PlatformPriceProvider` | **no** | no code, no name |
| 77xx | 7707 DSP_CREDIT_NOTE_ISSUANCE_FAILED | G1.Dsp | `G1.Dsp/Domains/Documents/DspDocumentService.cs:1479` | `DspDocumentService` | **no** | no code, no name |
| 77xx | 7709 DSP_RECEIPT_ISSUANCE_FAILED | G1.Dsp | `G1.Dsp/Domains/Documents/IDspReceiptAlerts.cs:38` | `LoggingDspReceiptAlerts` | **no** | no code, no name |
| 77xx | 7705 DSP_REFUND_NOTICE_UNMATCHED | G1.Dsp | `G1.Dsp/Domains/Documents/IDspRefundAlerts.cs:59` | `LoggingDspRefundAlerts` | **no** | no code, no name |
| 77xx | 7706 DSP_CREDIT_NOTE_OVER_CAP | G1.Dsp | `G1.Dsp/Domains/Documents/IDspRefundAlerts.cs:71` | `LoggingDspRefundAlerts` | **no** | no code, no name |
| 77xx | 7707 DSP_CREDIT_NOTE_ISSUANCE_FAILED | G1.Dsp | `G1.Dsp/Domains/Documents/IDspRefundAlerts.cs:85` | `LoggingDspRefundAlerts` | **no** | no code, no name |
| 77xx | 7708 DSP_ORDER_REOFFER_CAP_REACHED | G1.Dsp | `G1.Dsp/Domains/Offers/Contracts/IDispatchAlerts.cs:37` | `LoggingDispatchAlerts` | **no** | no code, no name |
