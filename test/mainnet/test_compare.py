#!/usr/bin/env python3
"""Unit tests for the classification logic of test/mainnet/compare.py.

Canned observations only — no node, no network.  Run from the repository
root either directly:

    python3 test/mainnet/test_compare.py -v

or through unittest discovery (`test` is also a stdlib package name, so
`python3 -m unittest test.mainnet.test_compare` does not resolve here):

    python3 -m unittest discover -s test/mainnet -t test/mainnet -v
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare  # noqa: E402

METHOD_MISSING = ("embedded.plasma.getVariables: {'code': -32601, 'message': "
                  "'the method embedded.plasma.getVariables does not "
                  "exist/is not available'}")


def pillar(name, weight, rank, produced):
    """One PillarInfo answer (producerAddress present, so normalize treats
    it as pillar info)."""
    return {"name": name, "rank": rank, "type": 2,
            "ownerAddress": "z1q" + name, "producerAddress": "z1p" + name,
            "withdrawAddress": "z1w" + name,
            "isRevocable": False, "revokeCooldown": 0, "revokeTimestamp": 0,
            "giveMomentumRewardPercentage": 0,
            "giveDelegateRewardPercentage": 0,
            "currentStats": {"producedMomentums": produced,
                             "expectedMomentums": 100},
            "weight": weight}


class TransportFailures(unittest.TestCase):
    def test_both_sides_transport_failure_is_error_not_pass(self):
        # Identical transport failures are not agreement: neither getter
        # returned an answer.
        status, detail = compare.classify_getter(
            "embedded.pillar.getAll",
            {"transportError": "timed out"}, {"transportError": "timed out"})
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "transport-failure-both-sides")

    def test_one_sided_transport_failure_is_error_not_fail(self):
        status, detail = compare.classify_getter(
            "embedded.pillar.getAll",
            {"transportError": "timed out"}, {"result": {"list": []}})
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "transport-failure-on-one-side")


class MethodMissing(unittest.TestCase):
    def test_missing_on_ref_success_on_test_is_info(self):
        # A getter added on dev (absent in v0.0.10): INFO, not FAIL.
        status, detail = compare.classify_getter(
            "embedded.plasma.getVariables",
            {"rpcError": METHOD_MISSING},
            {"result": {"basePlasma": 21000}})
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "method-missing-on-ref")

    def test_missing_on_test_success_on_ref_is_fail(self):
        # A getter the reference serves but the binary under test dropped
        # is a removed RPC surface: FAIL (regression), not the
        # one-sided-error branch and not a note.
        status, detail = compare.classify_getter(
            "embedded.token.getAll",
            {"result": {"count": 0, "list": []}},
            {"rpcError": METHOD_MISSING})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "method-missing-on-test")

    def test_missing_on_both_is_info_consistent(self):
        status, detail = compare.classify_getter(
            "embedded.future.getX",
            {"rpcError": METHOD_MISSING}, {"rpcError": METHOD_MISSING})
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "method-missing-on-both")


class IsMethodMissing(unittest.TestCase):
    def test_code_minus_32601_is_method_missing(self):
        self.assertTrue(compare.is_method_missing(METHOD_MISSING))

    def test_message_substring_without_code_is_not_method_missing(self):
        # "not available" / "does not exist" in an unrelated message must
        # not misclassify a real error as an absent method.
        self.assertFalse(compare.is_method_missing(
            "ledger.getAccountInfoByAddress: {'code': -32000, 'message': "
            "'account not available'}"))
        self.assertFalse(compare.is_method_missing(
            "embedded.htlc.getById: {'code': -32000, 'message': "
            "'the requested resource does not exist'}"))
        self.assertFalse(compare.is_method_missing(None))


class RpcErrors(unittest.TestCase):
    def test_identical_rpc_errors_are_pass(self):
        err = "embedded.htlc.getById: {'code': -32000, 'message': 'not found'}"
        status, _ = compare.classify_getter("embedded.htlc.getById",
                                            {"rpcError": err}, {"rpcError": err})
        self.assertEqual(status, "PASS")

    def test_different_rpc_errors_are_fail(self):
        status, detail = compare.classify_getter(
            "embedded.htlc.getById",
            {"rpcError": "a: {'message': 'not found'}"},
            {"rpcError": "a: {'message': 'internal error'}"})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "error-surface-differs")

    def test_error_on_one_side_is_fail(self):
        status, detail = compare.classify_getter(
            "embedded.bridge.getBridgeInfo",
            {"rpcError": "boom"}, {"result": {}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "error-on-one-side")


class ExpectedApiAdditions(unittest.TestCase):
    def test_allowlisted_extra_key_is_info(self):
        # requiredFusedPlasma on dev (Dynamic Plasma) must not fail a
        # dev-vs-v0.0.10 run.
        ref = {"result": {"availablePlasma": 100, "basePlasma": 21000,
                          "requiredDifficulty": 0}}
        test = {"result": {"availablePlasma": 100, "basePlasma": 21000,
                           "requiredDifficulty": 0,
                           "requiredFusedPlasma": 21000}}
        status, detail = compare.classify_getter(
            "embedded.plasma.getRequiredPoWForAccountBlock", ref, test)
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "expected-api-addition")
        self.assertEqual(detail["addedKeys"], ["requiredFusedPlasma"])
        self.assertIn("requiredFusedPlasma", detail["reasons"])

    def test_unlisted_extra_key_still_fails(self):
        status, detail = compare.classify_getter(
            "embedded.bridge.getBridgeInfo",
            {"result": {"unwrapCooldown": 10}},
            {"result": {"unwrapCooldown": 10, "surprise": 1}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["firstDiff"]["path"], "surprise")
        self.assertTrue(detail["firstDiff"]["refMissing"])

    def test_allowlisted_key_with_other_diff_still_fails(self):
        status, _ = compare.classify_getter(
            "embedded.plasma.getRequiredPoWForAccountBlock",
            {"result": {"availablePlasma": 100, "requiredDifficulty": 0}},
            {"result": {"availablePlasma": 200, "requiredDifficulty": 0,
                        "requiredFusedPlasma": 21000}})
        self.assertEqual(status, "FAIL")


class PillarGetAllNormalization(unittest.TestCase):
    def test_order_and_cache_fields_normalize_to_pass(self):
        # embedded.pillar.getAll: warm node sorts by descending weight,
        # cold node (weight 0) by ascending name; weight/rank/currentStats
        # come from the node-local consensus cache.  Same pillars, both
        # orderings, different cache values: PASS.
        warm = {"count": 2, "list": [pillar("bbb", "999999", 0, 55),
                                     pillar("aaa", "111111", 1, 10)]}
        cold = {"count": 2, "list": [pillar("aaa", "0", 0, 0),
                                     pillar("bbb", "0", 1, 0)]}
        status, detail = compare.classify_getter("embedded.pillar.getAll",
                                                 {"result": warm},
                                                 {"result": cold})
        self.assertEqual(status, "PASS", detail)

    def test_real_pillar_diff_still_fails(self):
        # Same normalization, but a non-cache field differs: FAIL.
        a = {"count": 1, "list": [pillar("aaa", "0", 0, 0)]}
        b = {"count": 1, "list": [dict(pillar("aaa", "0", 0, 0),
                                       giveMomentumRewardPercentage=10)]}
        status, detail = compare.classify_getter("embedded.pillar.getAll",
                                                 {"result": a}, {"result": b})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["firstDiff"]["path"],
                         "list[0].giveMomentumRewardPercentage")

    def test_get_by_owner_order_normalizes_to_pass(self):
        # embedded.pillar.getByOwner answers with the same PillarInfo list
        # (a plain list, not a {"list": ...} page) in the same node-local
        # weight order as getAll; the same sort key applies.
        warm = [pillar("bbb", "999999", 0, 55), pillar("aaa", "111111", 1, 10)]
        cold = [pillar("aaa", "0", 0, 0), pillar("bbb", "0", 1, 0)]
        status, detail = compare.classify_getter("embedded.pillar.getByOwner",
                                                 {"result": warm},
                                                 {"result": cold})
        self.assertEqual(status, "PASS", detail)


class ExpectedItemAdditions(unittest.TestCase):
    def test_item_key_addition_is_info(self):
        # embedded.plasma.getEntriesByAddress: dev adds isRevocable to
        # every entry; when that is the only difference the pair is INFO.
        ref = {"result": {"count": 1, "list": [{"amount": "1", "expirationHeight": 5}]}}
        test = {"result": {"count": 1, "list": [{"amount": "1", "expirationHeight": 5,
                                                "isRevocable": True}]}}
        status, detail = compare.classify_getter("embedded.plasma.getEntriesByAddress",
                                                 ref, test)
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "expected-api-addition")
        self.assertEqual(detail["addedKeys"], ["isRevocable"])

    def test_item_key_plus_other_diff_still_fails(self):
        ref = {"result": {"count": 1, "list": [{"amount": "1"}]}}
        test = {"result": {"count": 1, "list": [{"amount": "2", "isRevocable": True}]}}
        status, _ = compare.classify_getter("embedded.plasma.getEntriesByAddress",
                                            ref, test)
        self.assertEqual(status, "FAIL")

    def test_unlisted_item_key_still_fails(self):
        ref = {"result": {"count": 1, "list": [{"amount": "1"}]}}
        test = {"result": {"count": 1, "list": [{"amount": "1", "surprise": 1}]}}
        status, _ = compare.classify_getter("embedded.plasma.getEntriesByAddress",
                                            ref, test)
        self.assertEqual(status, "FAIL")


class ExpectedErrorSurface(unittest.TestCase):
    REF_ERR = ("embedded.bridge.getAllUnwrapTokenRequests: {'code': -32000, "
               "'message': 'unknown network'}")

    def test_ref_error_test_answer_allowlisted_is_info(self):
        # v0.0.10 fails the call on a stored request with a removed
        # network; dev filters it and answers: intended, INFO with reason.
        status, detail = compare.classify_getter(
            "embedded.bridge.getAllUnwrapTokenRequests",
            {"rpcError": self.REF_ERR},
            {"result": {"count": 0, "list": []}})
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "expected-error-surface-change")

    def test_ref_error_other_message_still_fails(self):
        status, detail = compare.classify_getter(
            "embedded.bridge.getAllUnwrapTokenRequests",
            {"rpcError": "boom"},
            {"result": {"count": 0, "list": []}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "error-on-one-side")

    def test_reverse_direction_not_allowlisted(self):
        # The binary under test erroring where the reference answers is a
        # regression, never an intended change.
        status, detail = compare.classify_getter(
            "embedded.bridge.getAllUnwrapTokenRequests",
            {"result": {"count": 0, "list": []}},
            {"rpcError": self.REF_ERR})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "error-on-one-side")


class ResultComparison(unittest.TestCase):
    def test_equal_results_pass(self):
        status, _ = compare.classify_getter(
            "embedded.bridge.getBridgeInfo",
            {"result": {"unwrapCooldown": 10}},
            {"result": {"unwrapCooldown": 10}})
        self.assertEqual(status, "PASS")

    def test_fail_carries_first_diff(self):
        status, detail = compare.classify_getter(
            "embedded.bridge.getBridgeInfo",
            {"result": {"unwrapCooldown": 10}},
            {"result": {"unwrapCooldown": 11}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "result-differs")
        self.assertEqual(detail["firstDiff"],
                         {"path": "unwrapCooldown", "ref": "10", "test": "11"})

    def test_paged_top_level_fields_are_compared(self):
        # page_all preserves fields next to "list" (count, qsrAmount, ...);
        # a disagreement on them is a FAIL even when the lists match.
        status, detail = compare.classify_getter(
            "embedded.stake.getEntriesByAddress",
            {"result": {"count": 1, "totalAmount": "100", "list": [{"x": 1}]}},
            {"result": {"count": 1, "totalAmount": "200", "list": [{"x": 1}]}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["firstDiff"]["path"], "totalAmount")


class GetterFrontierOutcome(unittest.TestCase):
    def test_evidence_errors_survive_unstable_frontiers(self):
        for attempt in (1, compare.FRONTIER_RETRIES):
            with self.subTest(attempt=attempt):
                status, detail, retry = compare.getter_frontier_outcome(
                    "ERROR", {"detail": "invalid-paging-evidence"}, False, attempt)
                self.assertEqual(status, "ERROR")
                self.assertEqual(detail["detail"], "invalid-paging-evidence")
                self.assertFalse(retry)

    def test_only_inconclusive_chain_diffs_degrade_after_retries(self):
        status, _, retry = compare.getter_frontier_outcome(
            "FAIL", {"detail": "result-differs"}, False, 1)
        self.assertEqual(status, "FAIL")
        self.assertTrue(retry)
        status, detail, retry = compare.getter_frontier_outcome(
            "FAIL", {"detail": "result-differs"}, False,
            compare.FRONTIER_RETRIES)
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "frontier-moved-during-getter")
        self.assertFalse(retry)
        status, _, retry = compare.getter_frontier_outcome(
            "PASS", {}, True, 1)
        self.assertEqual(status, "PASS")
        self.assertFalse(retry)


class GetterRunEvidence(unittest.TestCase):
    def test_invalid_paging_stays_error_through_real_run_retries(self):
        args = compare.argparse.Namespace(
            addr_count=0, sample_height=10000, batch_size=1, sample_out="")
        frontier = {"height": 7, "hash": "11" * 32}
        calls = [0]

        def moving_hash(_endpoint):
            calls[0] += 1
            return ("aa" if calls[0] % 2 else "bb") * 32

        invalid_obs = {"result": {"count": 1, "list": []},
                       "invalid": "short-page-before-count"}
        invalid_meta = {"Invalid": "short-page-before-count"}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(compare, "M2A_HEIGHTS", []), \
                mock.patch.object(compare, "GETTERS", [
                    ("embedded.accelerator.getAll", [("page",)])]), \
                mock.patch.object(compare, "gate"), \
                mock.patch.object(compare, "rpc", return_value=frontier), \
                mock.patch.object(compare, "sample_addresses", return_value=[]), \
                mock.patch.object(compare, "frontier_hash", side_effect=moving_hash), \
                mock.patch.object(compare, "observe",
                                  return_value=(invalid_obs, invalid_meta)), \
                mock.patch.object(compare, "compare_momentum_answer",
                                  side_effect=[("PASS", {}), ("PASS", {}), ("FAIL", {})]):
            args.sample_out = os.path.join(tmp, "sample.jsonl")
            buf = io.StringIO()
            compare.run("http://ref", "http://test", args, buf)
        records = [json.loads(line) for line in buf.getvalue().splitlines()]
        getter = [r for r in records if r.get("case") == "M-2c-getters"
                  and r.get("method") == "embedded.accelerator.getAll"]
        self.assertEqual(len(getter), 1)
        self.assertEqual(getter[0]["status"], "ERROR")
        self.assertEqual(getter[0]["detail"], "invalid-paging-evidence")
        self.assertNotIn("attempts", getter[0])


class PlasmaPoolComparison(unittest.TestCase):
    def test_pool_only_current_plasma_difference_is_info(self):
        ref = {"currentPlasma": 100, "maxPlasma": 100, "qsrAmount": "1"}
        test = {"currentPlasma": 90, "maxPlasma": 100, "qsrAmount": "1"}
        status, detail = compare.classify_getter(
            "embedded.plasma.get", {"result": ref}, {"result": test})
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "node-local-pool-field")
        self.assertEqual(detail["fields"], ["currentPlasma"])

    def test_confirmed_plasma_fields_and_missing_wire_keys_still_fail(self):
        ref = {"currentPlasma": 100, "maxPlasma": 100, "qsrAmount": "1"}
        for test in (
            {"currentPlasma": 90, "maxPlasma": 101, "qsrAmount": "1"},
            {"currentPlasma": 90, "maxPlasma": 100, "qsrAmount": "2"},
            {"maxPlasma": 100, "qsrAmount": "1"},
        ):
            with self.subTest(test=test):
                status, _ = compare.classify_getter(
                    "embedded.plasma.get", {"result": ref}, {"result": test})
                self.assertEqual(status, "FAIL")


class RpcEnvelopeValidation(unittest.TestCase):
    def _call(self, payload):
        response = io.BytesIO(json.dumps(payload).encode())
        with mock.patch.object(compare.urllib.request, "urlopen", return_value=response), \
                mock.patch.object(compare.time, "sleep"):
            return compare.rpc("http://mock", "ledger.getFrontierMomentum", retries=1)

    def test_malformed_answers_are_not_comparable_rpc_errors(self):
        bad = [
            {"jsonrpc": "2.0", "id": 1, "error": None},
            {"jsonrpc": "2.0", "id": 1, "error": "missing"},
            {"jsonrpc": "2.0", "id": 1, "error": {"message": "missing"}},
            {"jsonrpc": "2.0", "id": 1},
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self._call(payload)

    def test_valid_error_and_explicit_null_result_keep_their_meaning(self):
        with self.assertRaisesRegex(RuntimeError, "-32601"):
            self._call({"jsonrpc": "2.0", "id": 1,
                        "error": {"code": -32601, "message": "missing"}})
        self.assertIsNone(self._call({"jsonrpc": "2.0", "id": 1, "result": None}))


class PagingCompletionValidation(unittest.TestCase):
    def _observation(self, pages):
        def fake_rpc(_endpoint, _method, _params=None, **_kwargs):
            return pages[_params[-2]]

        with mock.patch.object(compare, "MAX_PAGES", 1), \
                mock.patch.object(compare, "rpc", side_effect=fake_rpc):
            return compare.observe("http://mock", "embedded.token.getAll", [], True)

    def test_equal_but_truncated_prefixes_are_error_not_pass(self):
        full = {0: {"count": 3000, "list": [{}] * compare.PAGE}}
        ref_obs, ref_meta = self._observation(full)
        test_obs, test_meta = self._observation(full)
        self.assertTrue(ref_meta["Truncated"])
        self.assertTrue(test_meta["Truncated"])
        status, detail = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "paging-truncated")

    def test_one_sided_truncation_is_incomplete_not_a_chain_diff(self):
        full = {0: {"count": 3000, "list": [{}] * compare.PAGE}}
        short = {0: {"count": 2, "list": [{}, {}]}}
        ref_obs, _ = self._observation(full)
        test_obs, test_meta = self._observation(short)
        self.assertNotIn("Truncated", test_meta)
        status, detail = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "paging-truncated")

    def test_short_terminal_page_at_the_cap_is_complete(self):
        short = {0: {"count": 2, "list": [{}, {}]}}
        ref_obs, ref_meta = self._observation(short)
        test_obs, test_meta = self._observation(short)
        self.assertNotIn("Truncated", ref_meta)
        self.assertNotIn("Truncated", test_meta)
        status, _ = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "PASS")

    def test_short_page_before_declared_count_is_incomplete(self):
        incomplete = {0: {"count": 1, "list": []}}
        ref_obs, ref_meta = self._observation(incomplete)
        test_obs, test_meta = self._observation(incomplete)
        self.assertEqual(ref_meta["Invalid"], "short-page-before-count")
        self.assertEqual(test_meta["Invalid"], "short-page-before-count")
        status, detail = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "invalid-paging-evidence")

    def test_empty_page_with_zero_count_is_complete(self):
        empty = {0: {"count": 0, "list": []}}
        ref_obs, ref_meta = self._observation(empty)
        test_obs, test_meta = self._observation(empty)
        self.assertNotIn("Invalid", ref_meta)
        self.assertNotIn("Invalid", test_meta)
        status, _ = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "PASS")


class FrontierHashValidation(unittest.TestCase):
    def test_missing_or_malformed_hash_is_rejected(self):
        for answer in ({"height": 7}, {"height": 7, "hash": None},
                       {"height": 7, "hash": "not-a-hash"}, {"height": 7, "hash": "ab"}):
            with self.subTest(answer=answer), mock.patch.object(compare, "rpc", return_value=answer), \
                    self.assertRaises(ValueError):
                compare.frontier_hash("http://mock")

    def test_valid_hash_is_returned(self):
        answer = {"height": 7, "hash": "ab" * 32}
        with mock.patch.object(compare, "rpc", return_value=answer):
            self.assertEqual(compare.frontier_hash("http://mock"), "ab" * 32)


class MomentumAnswerValidation(unittest.TestCase):
    def _answer(self, height, entries=1):
        row = {"momentum": {"height": height, "hash": "11" * 32,
                            "changesHash": "22" * 32, "version": 1,
                            "chainIdentifier": 1}, "blocks": []}
        return {"list": [row for _ in range(entries)]}

    def test_valid_exact_momentum_at_requested_height_passes(self):
        status, _ = compare.compare_momentum_answer(
            self._answer(7), self._answer(7), expected_height=7)
        self.assertEqual(status, "PASS")

    def test_one_sided_availability_mismatch_remains_a_chain_failure(self):
        status, detail = compare.compare_momentum_answer(
            {"list": []}, self._answer(7), expected_height=7)
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "momentum-availability-mismatch")

    def test_wrong_or_multiple_momenta_are_incomplete_evidence(self):
        cases = (
            (self._answer(8), self._answer(8)),
            (self._answer(7, entries=2), self._answer(7, entries=2)),
            ({"list": []}, {"list": []}),
        )
        for ref, test in cases:
            with self.subTest(ref=ref, test=test):
                status, detail = compare.compare_momentum_answer(
                    ref, test, expected_height=7)
                self.assertEqual(status, "ERROR")
                self.assertEqual(detail["detail"], "invalid-momentum-evidence")


class SampledMomentumValidation(unittest.TestCase):
    SEED = "11" * 32
    S = 10000

    @classmethod
    def setUpClass(cls):
        seed = bytes.fromhex(cls.SEED)
        cls.heights = []
        for i in range(2):
            digest = compare.hashlib.sha3_256(seed + i.to_bytes(8, "big")).digest()
            cls.heights.append(1 + int.from_bytes(digest[:8], "big") % cls.S)
        assert cls.heights[0] != cls.heights[1]

    def _sample(self, pages, seed_page=None, ref_seed_page=None):
        def fake_rpc(endpoint, method, _params=None, **_kwargs):
            if method == "ledger.getMomentumsByHeight":
                if endpoint == "http://ref" and ref_seed_page is not None:
                    return ref_seed_page
                return seed_page or {"list": [{"height": self.S, "hash": self.SEED}]}
            if method == "ledger.getAccountBlocksByPage":
                return {"list": [{"height": 7, "hash": "22" * 32}]}
            raise AssertionError(method)

        with mock.patch.object(compare, "rpc", side_effect=fake_rpc), \
                mock.patch.object(compare, "detailed",
                                  side_effect=lambda _endpoint, h: pages[h]):
            return compare.sample_addresses("http://test", "http://ref", self.S, 1, io.StringIO())

    def test_wrong_or_multiple_seed_momenta_are_rejected(self):
        h = self.heights[0]
        pages = {h: {"list": [{"momentum": {"height": h},
                               "blocks": [{"address": "z1qa"}]}]}}
        bad_seed_pages = (
            {"list": [{"height": self.S + 1, "hash": self.SEED}]},
            {"list": [{"height": self.S, "hash": self.SEED}] * 2},
        )
        for seed_page in bad_seed_pages:
            with self.subTest(seed_page=seed_page), \
                    self.assertRaisesRegex(SystemExit, "sample rule"):
                self._sample(pages, seed_page=seed_page)

    def test_empty_sampled_momentum_aborts_instead_of_consuming_the_draw(self):
        pages = {
            self.heights[0]: {"list": []},
            self.heights[1]: {"list": [{"momentum": {"height": self.heights[1]},
                                       "blocks": [{"address": "z1qa"}]}]},
        }
        with self.assertRaisesRegex(SystemExit, "sample rule"):
            self._sample(pages)

    def test_wrong_sampled_height_is_rejected(self):
        h = self.heights[0]
        pages = {h: {"list": [{"momentum": {"height": h + 1},
                               "blocks": [{"address": "z1qa"}]}]}}
        with self.assertRaisesRegex(SystemExit, "sample rule"):
            self._sample(pages)

    def test_valid_empty_momentum_remains_a_valid_draw(self):
        pages = {
            self.heights[0]: {"list": [{"momentum": {"height": self.heights[0]}, "blocks": []}]},
            self.heights[1]: {"list": [{"momentum": {"height": self.heights[1]},
                                       "blocks": [{"address": "z1qa"}]}]},
        }
        rows = self._sample(pages)
        self.assertEqual(rows, [{"address": "z1qa", "foundHeight": self.heights[1],
                                 "accountHeight": 7, "frontierBlockHash": "22" * 32}])

    def test_non_integer_seed_height_is_rejected(self):
        h = self.heights[0]
        pages = {h: {"list": [{"momentum": {"height": h},
                               "blocks": [{"address": "z1qa"}]}]}}
        with self.assertRaisesRegex(SystemExit, "non-integer/wrong height"):
            self._sample(pages, seed_page={"list": [{"height": float(self.S),
                                                     "hash": self.SEED}]})

    def test_non_integer_sampled_height_is_rejected(self):
        h = self.heights[0]
        pages = {h: {"list": [{"momentum": {"height": float(h)},
                               "blocks": [{"address": "z1qa"}]}]}}
        with self.assertRaisesRegex(SystemExit, "non-integer/wrong height"):
            self._sample(pages)

    def test_malformed_sampled_blocks_cannot_be_an_empty_draw(self):
        h = self.heights[0]
        for value in (None, False, 0, {}, "not-a-list", [None]):
            with self.subTest(value=value), \
                    self.assertRaisesRegex(SystemExit, "malformed blocks"):
                self._sample({h: {"list": [{"momentum": {"height": h},
                                           "blocks": value}]}})


class StrictRpcEnvelopeValidation(unittest.TestCase):
    def _call(self, payload):
        response = io.BytesIO(json.dumps(payload).encode())
        with mock.patch.object(compare.urllib.request, "urlopen", return_value=response), \
                mock.patch.object(compare.time, "sleep"):
            return compare.rpc("http://mock", "ledger.getFrontierMomentum", retries=1)

    def test_version_id_and_single_answer_are_required(self):
        bad = [
            {"id": 1, "result": None},
            {"jsonrpc": "1.0", "id": 1, "result": None},
            {"jsonrpc": "2.0", "result": None},
            {"jsonrpc": "2.0", "id": 2, "result": None},
            {"jsonrpc": "2.0", "id": True, "result": None},
            {"jsonrpc": "2.0", "id": 1, "result": None,
             "error": {"code": -32000, "message": "boom"}},
        ]
        for payload in bad:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self._call(payload)

    def test_valid_error_and_null_result_remain_valid(self):
        with self.assertRaisesRegex(RuntimeError, "-32601"):
            self._call({"jsonrpc": "2.0", "id": 1,
                        "error": {"code": -32601, "message": "missing"}})
        self.assertIsNone(self._call({"jsonrpc": "2.0", "id": 1, "result": None}))


class StructuredMethodMissing(unittest.TestCase):
    def test_structured_minus_32601_code_is_method_missing(self):
        status, detail = compare.classify_getter(
            "embedded.future.getX",
            {"rpcError": "wire text need not contain the code", "rpcCode": -32601},
            {"result": {"list": []}})
        self.assertEqual(status, "INFO")
        self.assertEqual(detail["detail"], "method-missing-on-ref")

    def test_code_substring_in_an_unrelated_message_is_not_method_missing(self):
        err = ("embedded.bridge.getBridgeInfo: {'code': -32000, 'message': "
               "'wrapped -32601 from state'}")
        status, detail = compare.classify_getter(
            "embedded.bridge.getBridgeInfo",
            {"rpcError": err, "rpcCode": -32000},
            {"result": {"unwrapCooldown": 10}})
        self.assertEqual(status, "FAIL")
        self.assertEqual(detail["detail"], "error-on-one-side")

    def test_rpc_error_code_reaches_the_real_observation(self):
        response = io.BytesIO(json.dumps({
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32601, "message": "missing"},
        }).encode())
        with mock.patch.object(compare.urllib.request, "urlopen", return_value=response), \
                mock.patch.object(compare.time, "sleep"):
            with self.assertRaises(RuntimeError) as caught:
                compare.rpc("http://mock", "embedded.future.getX", retries=1)
        with mock.patch.object(compare, "rpc", side_effect=caught.exception):
            obs, _ = compare.observe("http://mock", "embedded.future.getX", [], False)
        self.assertEqual(obs.get("rpcCode"), -32601)


class StrictMomentumEvidence(unittest.TestCase):
    def _answer(self, height=7):
        return {"list": [{
            "momentum": {"height": height, "hash": "11" * 32,
                         "changesHash": "22" * 32, "version": 1,
                         "chainIdentifier": 1},
            "blocks": [],
        }]}

    def _compare(self, ref, test, expected_height=7):
        return compare.compare_momentum_answer(
            ref, test, expected_height=expected_height)

    def test_missing_or_non_list_blocks_are_invalid_even_when_equal(self):
        for label, value in (
            ("missing", ...), ("null", None), ("boolean", False),
            ("number", 0), ("string", "not-a-list"), ("object", {}),
        ):
            with self.subTest(value=label):
                ref, test = self._answer(), self._answer()
                for answer in (ref, test):
                    if value is ...:
                        del answer["list"][0]["blocks"]
                    else:
                        answer["list"][0]["blocks"] = value
                status, detail = self._compare(ref, test)
                self.assertEqual(status, "ERROR")
                self.assertEqual(detail["detail"], "invalid-momentum-evidence")

    def test_non_object_block_entries_are_invalid_even_when_equal(self):
        for value in (None, "not-an-object", 0, []):
            with self.subTest(value=value):
                ref, test = self._answer(), self._answer()
                ref["list"][0]["blocks"] = [value]
                test["list"][0]["blocks"] = [value]
                status, detail = self._compare(ref, test)
                self.assertEqual(status, "ERROR")
                self.assertEqual(detail["detail"], "invalid-momentum-evidence")

    def test_boolean_and_float_heights_are_not_integer_evidence(self):
        for height, expected in ((True, 1), (7.0, 7)):
            with self.subTest(height=height):
                status, detail = self._compare(
                    self._answer(height), self._answer(height), expected)
                self.assertEqual(status, "ERROR")
                self.assertEqual(detail["detail"], "invalid-momentum-evidence")

    def test_valid_empty_blocks_remain_a_pass(self):
        status, _ = self._compare(self._answer(), self._answer())
        self.assertEqual(status, "PASS")


class StrictPagingEvidence(unittest.TestCase):
    def _observation(self, pages):
        def fake_rpc(_endpoint, _method, params=None, **_kwargs):
            return pages[params[-2]]

        with mock.patch.object(compare, "MAX_PAGES", 5), \
                mock.patch.object(compare, "rpc", side_effect=fake_rpc):
            return compare.observe("http://mock", "embedded.token.getAll", [], True)

    def _assert_invalid(self, pages):
        ref_obs, ref_meta = self._observation(pages)
        test_obs, test_meta = self._observation(pages)
        self.assertIn("Invalid", ref_meta)
        self.assertIn("Invalid", test_meta)
        status, detail = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "invalid-paging-evidence")

    def test_malformed_pages_lists_and_counts_are_invalid(self):
        pages = (
            None,
            [],
            {"count": 0},
            {"list": None},
            {"count": 1, "list": None},
            {"count": 0, "list": {}},
            {"count": False, "list": []},
            {"count": -1, "list": []},
            {"count": 1.0, "list": []},
        )
        for page in pages:
            with self.subTest(page=page):
                self._assert_invalid({0: page})

    def test_declared_count_cannot_change_between_pages(self):
        # A smaller second count equal to the merged prefix would otherwise
        # make the walk look complete; only the stability check rejects it.
        self._assert_invalid({
            0: {"count": 1001, "list": [{}] * compare.PAGE},
            1: {"count": 1000, "list": []},
        })

    def test_more_items_than_the_declared_count_are_invalid(self):
        self._assert_invalid({0: {"count": 1, "list": [{}, {}]}})

    def test_oversized_page_is_invalid_even_without_a_count(self):
        self._assert_invalid({0: {"list": [{}] * (compare.PAGE + 1)}})

    def test_legacy_null_empty_list_is_normalized(self):
        # v0.0.10 can emit list:null when no entries remain; dev emits [].
        ref_obs, ref_meta = self._observation({0: {"count": 0, "list": None}})
        test_obs, _ = self._observation({0: {"count": 0, "list": []}})
        self.assertNotIn("Invalid", ref_meta)
        self.assertEqual(ref_obs["result"]["list"], [])
        status, _ = compare.classify_getter(
            "embedded.bridge.getAllUnsignedWrapTokenRequests", ref_obs, test_obs)
        self.assertEqual(status, "PASS")

    def test_legacy_null_expected_terminal_suffix_is_normalized(self):
        legacy = {0: {"count": 1000, "list": [{}] * compare.PAGE},
                  1: {"count": 1000, "list": None}}
        modern = {0: {"count": 1000, "list": [{}] * compare.PAGE},
                  1: {"count": 1000, "list": []}}
        ref_obs, ref_meta = self._observation(legacy)
        test_obs, _ = self._observation(modern)
        self.assertNotIn("Invalid", ref_meta)
        self.assertEqual(ref_meta["Pages"], 2)
        status, _ = compare.classify_getter(
            "embedded.bridge.getAllUnsignedWrapTokenRequests", ref_obs, test_obs)
        self.assertEqual(status, "PASS")

    def test_null_page_with_outstanding_entries_is_invalid(self):
        self._assert_invalid({
            0: {"count": 1001, "list": [{}] * compare.PAGE},
            1: {"count": 1001, "list": None},
        })

    def test_full_declared_page_requires_an_empty_next_page(self):
        complete = {0: {"count": 1000, "list": [{}] * compare.PAGE},
                    1: {"count": 1000, "list": []}}
        ref_obs, ref_meta = self._observation(complete)
        self.assertNotIn("Invalid", ref_meta)
        self.assertEqual(ref_meta["Pages"], 2)
        with_extra = {0: {"count": 1000, "list": [{}] * compare.PAGE},
                      1: {"count": 1000, "list": [{}]}}
        test_obs, test_meta = self._observation(with_extra)
        self.assertEqual(test_meta["Invalid"], "more-items-than-count")
        status, detail = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "ERROR")
        self.assertEqual(detail["detail"], "invalid-paging-evidence")

    def test_valid_multi_page_and_missing_count_controls_pass(self):
        complete = {
            0: {"count": 1001, "list": [{}] * compare.PAGE},
            1: {"count": 1001, "list": [{}]},
        }
        ref_obs, _ = self._observation(complete)
        test_obs, _ = self._observation(complete)
        status, _ = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "PASS")
        self.assertEqual(len(ref_obs["result"]["list"]), 1001)

        # Some list APIs have no count field; an explicit terminal list is
        # still complete evidence when its shape is valid.
        ref_obs, ref_meta = self._observation({0: {"list": []}})
        test_obs, _ = self._observation({0: {"list": []}})
        self.assertNotIn("Invalid", ref_meta)
        status, _ = compare.classify_getter(
            "embedded.token.getAll", ref_obs, test_obs)
        self.assertEqual(status, "PASS")


if __name__ == "__main__":
    unittest.main()
