# Prior fast-bridge e2e failures — root causes and disposition

The 2026-12-10 attempts were reviewed against the test code, node logs and
retained chain. Every collected teardown had five nodes, identical frontiers,
zero restarts and zero logged rollbacks. The failures below were fixture,
ABI-typing, observation or harness-state defects, not a consensus or bridge-rule
failure.

| Attempt | Failure | Root cause and current disposition |
|---|---|---|
| 1 / FB-8 | expected one time challenge, read two | Completed challenges remain stored with zero `ParamsHash`; select the `NominateGuardians` entry by method name (`fast_test.go:1431-1442`). FB-9's `security not initialized` was cascade fallout. |
| 2 / FB-3 | inconclusive delay observation | Polling did not capture the pair list both immediately before and on the applying receive; no delay contradiction. This documented observation sensitivity can recur. |
| 2 / FB-11 | ABI pack panic | `int` was supplied for `uint8` decimals; fixed with `uint8(8)`. |
| 3 / FB-11 | token Issue rejected | Fixture name/symbol/domain/decimals failed send validation. The current `BridgeOwned` / `BOW<height>` / `e2e.test` / 8-decimal fixture succeeds. |
| 3 / FB-12 | unchanged-state probe differed | `redeemableIn` is RPC-computed from the advancing frontier, not stored state. Compare stable stored fields while redemption is pending. |
| 3 / FB-12 | early Redeem succeeded | Execution crossed the delay before the call ran. Current code uses delay 8 and checks the executing momentum height explicitly. |
| 3 / FB-13 | index-out-of-range panic | Cascade from failed Issue: index zero of an empty token list. Current code checks `bowZts` first. |
| 4 / FB-11 | insufficient QSR | The wrong-asset negative call exceeded the user's QSR balance; reduced to one QSR so the bridge receives and refunds it. |
| 4 / FB-13 | ABI pack panic | `int` was supplied for `uint32` log index; fixed with `uint32(0)`. |
| final 2026-12-10 / FB-13 | Mint receive status 2 | The custom ZTS remained user-owned. Wrap's burn succeeded because the token was burnable, but non-ZNN/QSR Mint requires `tokenInfo.Owner == sendBlock.Address` (`token.go:243-254`). Added the same `UpdateToken(..., BridgeContract, ...)` ownership transfer used by `createZtsOwnedByBridge` (`z_bridge_test.go:3827-3863`). |
| final 2026-12-10 / FB-14, FB-15 | four-minute receive timeouts | Secondary contamination: FB-13 had announced the expected mint payout before checking the Mint result; the failed mint left that expectation unmet. Emergency itself executed before the later timeout. The ownership fix removes the root cause. |

Evidence: `results/m13-bridge-e2e-20261210/` (all attempt logs and collected
node logs). The independent read-only failure analysis was cross-checked by an
explore subagent on 2026-12-11; no additional production-code defect was found.

## 2026-12-11 first fresh run — second-hop selector mismatch

The ownership transfer fixed the contract Mint: BOW12 total supply moved from
950.5 to 957.5 (the 7 BOW mint), and the token owner was the bridge. FB-13 still
timed out because its payment announcement used the outer `Redeem` selector.
The driver attributes a second-hop TokenContract→user payout to the immediate
`Mint` call/receive that directly made it (`driver.go:1196-1203,1272-1284`),
so `claimExpected` never matched the Redeem selector. Changed the expectation
to `mintData`. The stale expectation again contaminated FB-14/FB-15; the run
was stopped at that point because it could not pass. This was a test-selector
defect, not a failed mint or bridge-rule defect.
