# MCP controls for payment and research tools

A payment must reach the intended tool once with approved terms. A research
note marked as restricted must stay inside the institution. Use the
[checkout example](../examples/mcp/finance.py) with synthetic data to exercise
these two boundaries. No payment network or model credentials are needed.

```sh
python -m pip install ./bindings/python
python -I integration/optional/test_finance.py -v
python -I integration/optional/test_interceptors.py -v
```

The [tests](../integration/optional/test_finance.py) use a loopback HTTP
sink, a fake clearance decision and the installed Rust scanner. The
[Go probe](../integration/optional/test_mcp_go.py) separately exercises
the working group's Go client against a Python MCP server through
`scripts/check-mcp-live.sh`. It uses a synthetic read tool.

## What a passing test establishes

The sources below apply to different entities, transactions and jurisdictions.
These are engineering examples. A pass does not certify compliance.

| Reference | Observable test | Still owned by the institution |
| --- | --- | --- |
| [PCI DSS display](https://www.pcisecuritystandards.org/faqs/1071/) and [sensitive authentication data](https://www.pcisecuritystandards.org/faqs/1533/) | Deny raw card arguments and extra fields including PIN, CVV and track data. Mask the entire card number in the release copy. Reject a split number, unexpected channel or inconsistent copy. | Determine scope, protect storage and enforce prohibitions on retaining authentication data after authorization. Inspect upstream traces and backups separately. |
| [EU payment authentication RTS, Article 5](https://eur-lex.europa.eu/eli/reg_del/2018/389/oj) | Require exact approved amount in minor units, payee, currency, operation and tool revision. Reject floats, booleans, duplicate keys and extra arguments. | Authenticate the payer and implement dynamic linking where applicable. The equality test provides no authentication code. |
| [FINRA 3310](https://www.finra.org/rules-guidance/rulebooks/finra-rules/3310) and [3110](https://www.finra.org/rules-guidance/rulebooks/finra-rules/3110) | Block pending, unavailable or negative host clearance. A caller-supplied approval flag cannot authorize a call. | Run supervisory and AML programs, customer checks, sanctions screening where applicable, transaction monitoring, escalation and reporting. No lists are queried here. |
| [US Regulation S-P](https://www.sec.gov/newsroom/press-releases/2024-58) and [Korean PIPA Article 24-2](https://www.law.go.kr/lsLinkCommonInfo.do?lsJoLnkSeq=1006184231) | Reject synthetic SSN, Korean resident-number and GB IBAN shapes on research egress. Keep raw fields out of the example's event records. | Establish permitted processing, access controls, safeguards and incident response. |
| [EU Market Abuse Regulation, Articles 8, 10 and 14](https://eur-lex.europa.eu/eli/reg/2014/596) | Reject explicit MNPI, wall-crossed and client-order-flow markers, including one added after enrichment. | Apply trusted classification, information barriers, restricted lists and trade surveillance. Unlabelled inside information cannot be identified reliably with these patterns. |
| [FINRA 4511](https://www.finra.org/rules-guidance/rulebooks/finra-rules/4511) and [Korean Electronic Financial Transactions Act Article 22](https://www.law.go.kr/LSW/lsLinkCommonInfo.do?lsJoLnkSeq=1032978283) | Correlate dispatch, withheld outcomes and replay attempts by synthetic operation ID. | Preserve required originals in an authorized system. Apply retention, access and disposal rules separately. In-memory events are insufficient for regulated recordkeeping. |

## Interceptor order and limits

The [draft SEP-2624 execution model](https://github.com/modelcontextprotocol/experimental-ext-interceptors/blob/b488d14e34564dbe4e325632bd73d5f29b25af78/docs/sep.md#execution-model)
orders hooks by trust boundary. The example runs active, fail-closed checks.

1. **Send** the final approved request only after all enrichment. The request
   validator inspects decoded fields without rewriting them. The host checks
   exact terms and requires explicit clearance. It owns serialization and
   hands immutable bytes to a trusted sender. The sample accepts one tool,
   GBP or EUR and 1–100,000 minor units. This cap is a fixture choice.
2. **Receive** a decoded result from a trusted transport that enforces size
   limits and rejects duplicate keys. Validate the receipt schema and terms
   before invoking the response mutator. Release only the expected sanitized
   receipt. Never turn a failed or malformed payment into success.
3. **Reconcile** a lost response or withheld result. The payment may already
   have executed. Zero target bytes applies only to pre-dispatch denial.
   The host sees sensitive inputs. Protect its logs and the policy endpoint.

For the pinned SDK, read the [Go wire conventions](interceptors.md#go-interceptor-client).
A successful chain status alone cannot prove approval. The Go probe checks
the validation envelope, blocking message severity and both mutation copies.

Use only the validator from `research_request_hooks()` for research exports.
Masking a classification label could leave the underlying content exposed.
The 13–19 digit pattern intentionally includes invalid checksums and can
block legitimate IDs. It also catches the synthetic Korean ID shape.
The sample does not decode arbitrary encodings or recognize every account,
credential or language. Payment fields outside its schema are rejected.

## MCP Financial Services Interest Group

The [FSIG charter](https://modelcontextprotocol.io/community/interest-groups/financial-services)
describes work on auditability, provenance and guardrails. The following
issues are proposals, not conformance criteria.

- [Approval fidelity](https://github.com/modelcontextprotocol/financial-services-interest-group/issues/13)
  motivates pinning a trusted revision. The host must also bind the actual
  server, principal, tool schema and displayed metadata to that approval.
- [Outcome recovery](https://github.com/modelcontextprotocol/financial-services-interest-group/issues/20)
  motivates consuming one approval before dispatch. A lock protects concurrent
  calls on one instance only. Use durable idempotency and a status lookup
  across processes and restarts.
- [Lineage](https://github.com/modelcontextprotocol/financial-services-interest-group/issues/16)
  and [audit evidence](https://github.com/modelcontextprotocol/financial-services-interest-group/issues/17)
  require more than a correlation ID. Source permissions, parent links and
  independently verifiable records remain outside the example.
- [Payment proof](https://github.com/modelcontextprotocol/financial-services-interest-group/issues/22)
  concerns payment for tool use. This example checks a payment tool's output
  and cannot verify settlement or issue proof of payment.
