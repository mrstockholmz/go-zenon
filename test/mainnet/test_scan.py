#!/usr/bin/env python3
"""Unit tests for test/mainnet/scan.py.

Canned observations only — no node, no network.  Run from the repository
root either directly:

    python3 test/mainnet/test_scan.py -v

or through unittest discovery:

    python3 -m unittest discover -s test/mainnet -v
"""
import base64
import hashlib
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scan  # noqa: E402

# secp256k1 generator G (both X and Y >= 2^248; Y is even).
SECP256K1_GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
SECP256K1_GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8

# Repo bridge fixtures (vm/embedded/implementation/bridge_test.go &
# vm/embedded/tests/z_bridge_test.go).
VALID_COMPRESSED_B64 = "AhOiqdjx002Cj8o1jxTM5LqywbgNFZwUPJuR9ffdQwFP"
SHORT_X_COMPRESSED_B64 = "AgB3WPsbAbaMAZdHlFw58Q8936u9QISPZ358k3ze48Zm"

# Deterministic secp256k1 points with X >= 2^248 and one Y parity < 2^248:
# - SHORT_Y_ROOT_*: primary square root y = rhs**((p+1)/4) mod p is < 2^248
#   (even, prefix 0x02), while p - y is >= 2^248 (odd, prefix 0x03).
SHORT_Y_ROOT_X = 0x01000000000000000000000000000000000000000000000000000000000000A4
SHORT_Y_ROOT_Y = 0x002B873E29F2E595CDCB4F6716C2498A340710BB1E3A875B76D08CF9D1974326

# - SHORT_Y_NEG_*: primary square root y is >= 2^248 (odd, prefix 0x03), while
#   the negated root p - y is < 2^248 (even, prefix 0x02).
SHORT_Y_NEG_X = 0x01000000000000000000000000000000000000000000000000000000000000AA
SHORT_Y_NEG_Y = 0x001FC55B7307C0EF96B96254CA351CE50608D0F95E5954D578F44A19224200E4

# x < SECP256K1_P where x^3 + 7 is a quadratic non-residue mod p.
NON_RESIDUE_X = 0x0100000000000000000000000000000000000000000000000000000000000004


def pack_change_tss_key(pub_key_bytes):
    """Build a ChangeTssECDSAPubKey(string,string,string) ABI payload with
    pub_key_bytes as the first string argument (matches scan.abi_first_string)."""
    head = (
        (96).to_bytes(32, "big")
        + (96 + 32 + ((len(pub_key_bytes) + 31) // 32) * 32).to_bytes(32, "big")
        + (96 + 32 + ((len(pub_key_bytes) + 31) // 32) * 32 + 32).to_bytes(32, "big")
    )
    pad = (-len(pub_key_bytes)) % 32
    tail1 = len(pub_key_bytes).to_bytes(32, "big") + pub_key_bytes + b"\x00" * pad
    empty = (0).to_bytes(32, "big")
    return scan.BRIDGE_KEY_SELECTOR + head + tail1 + empty + empty


def wire_hash(label):
    """Deterministic valid 32-byte hashes for canned wire observations."""
    return hashlib.sha256(label.encode()).hexdigest()


def make_bridge_key_block(pub_key_b64, block_hash="bhash", difficulty="0"):
    if isinstance(pub_key_b64, str):
        pub_key_b64 = pub_key_b64.encode()
    payload = pack_change_tss_key(pub_key_b64)
    return {
        "hash": wire_hash(block_hash),
        "address": "z1qsender",
        "toAddress": scan.BRIDGE_CONTRACT,
        "blockType": scan.USER_SEND,
        "difficulty": difficulty,
        "data": base64.b64encode(payload).decode(),
    }


def make_plain_block(block_hash, difficulty="0"):
    return {
        "hash": wire_hash(block_hash),
        "address": "z1qsender",
        "toAddress": "z1qrecipient",
        "blockType": scan.USER_SEND,
        "difficulty": difficulty,
        "data": "",
    }


def run_scan_blocks(pages_by_height, bridge_info, from_h=2, to_h=2):
    """Execute scan.scan_blocks with mocked RPC responses and parse the JSONL."""
    def fake_rpc(_endpoint, method, params=None):
        if method == "ledger.getDetailedMomentumsByHeight":
            h, want = params
            items = []
            for cur in range(h, h + want):
                if cur in pages_by_height:
                    items.append(pages_by_height[cur])
            return {"list": items, "more": False}
        if method == "embedded.bridge.getBridgeInfo":
            return bridge_info
        raise AssertionError(f"unexpected RPC call: {method} {params}")

    buf = io.StringIO()
    with mock.patch.object(scan, "rpc", side_effect=fake_rpc):
        res = scan.scan_blocks("http://mock", from_h, to_h, buf)
    records = [json.loads(line) for line in buf.getvalue().splitlines()]
    return res, records


def uncompressed_b64(x, y):
    raw = b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")
    return base64.b64encode(raw).decode()


class Secp256k1DecompressAndCurve(unittest.TestCase):
    def test_compressed_normal_coordinates(self):
        comp_even = b"\x02" + SECP256K1_GX.to_bytes(32, "big")
        comp_odd = b"\x03" + SECP256K1_GX.to_bytes(32, "big")

        self.assertTrue(scan.secp256k1_on_curve(comp_even))
        self.assertEqual(
            scan.secp256k1_decompress_coords(comp_even),
            (SECP256K1_GX, SECP256K1_GY),
        )
        self.assertTrue(scan.secp256k1_on_curve(comp_odd))
        self.assertEqual(
            scan.secp256k1_decompress_coords(comp_odd),
            (SECP256K1_GX, scan.SECP256K1_P - SECP256K1_GY),
        )

        # Repo fixture key should decompress with both coordinates >= 2^248.
        fixture_dec = base64.b64decode(VALID_COMPRESSED_B64)
        self.assertTrue(scan.secp256k1_on_curve(fixture_dec))
        coords = scan.secp256k1_decompress_coords(fixture_dec)
        self.assertIsNotNone(coords)
        self.assertGreaterEqual(coords[0], scan.SHORT_COORD_THRESHOLD)
        self.assertGreaterEqual(coords[1], scan.SHORT_COORD_THRESHOLD)
        self.assertEqual(coords[1] & 1, fixture_dec[0] & 1)

    def test_compressed_leading_zero_x(self):
        dec = base64.b64decode(SHORT_X_COMPRESSED_B64)
        self.assertTrue(scan.secp256k1_on_curve(dec))
        coords = scan.secp256k1_decompress_coords(dec)
        self.assertIsNotNone(coords)
        x, y = coords
        self.assertLess(x, scan.SHORT_COORD_THRESHOLD)
        self.assertGreaterEqual(y, scan.SHORT_COORD_THRESHOLD)
        self.assertEqual(y & 1, dec[0] & 1)
        self.assertEqual((y * y - (pow(x, 3, scan.SECP256K1_P) + 7)) % scan.SECP256K1_P, 0)

    def test_compressed_leading_zero_y_parity_selection(self):
        # Verify parity selection picks y vs SECP256K1_P - y in BOTH cases:
        # 1) primary sqrt is < 2^248; 2) negated sqrt (p - y) is < 2^248.
        for x, y_small in (
            (SHORT_Y_ROOT_X, SHORT_Y_ROOT_Y),
            (SHORT_Y_NEG_X, SHORT_Y_NEG_Y),
        ):
            y_large = scan.SECP256K1_P - y_small
            self.assertGreaterEqual(x, scan.SHORT_COORD_THRESHOLD)
            self.assertLess(y_small, scan.SHORT_COORD_THRESHOLD)
            self.assertGreaterEqual(y_large, scan.SHORT_COORD_THRESHOLD)

            small_prefix = bytes([2 + (y_small & 1)])
            large_prefix = bytes([2 + (y_large & 1)])
            self.assertNotEqual(small_prefix, large_prefix)

            key_small = small_prefix + x.to_bytes(32, "big")
            key_large = large_prefix + x.to_bytes(32, "big")

            self.assertEqual(scan.secp256k1_decompress_coords(key_small), (x, y_small))
            self.assertEqual(scan.secp256k1_decompress_coords(key_large), (x, y_large))
            self.assertTrue(scan.secp256k1_on_curve(key_small))
            self.assertTrue(scan.secp256k1_on_curve(key_large))

    def test_compressed_odd_leading_zero_y(self):
        # Also verify an odd short Y (prefix 0x03 is short, 0x02 is normal).
        # Find the smallest x >= 2^248 with an odd y < 2^248 on secp256k1.
        p = scan.SECP256K1_P
        x = scan.SHORT_COORD_THRESHOLD
        found = None
        while found is None:
            rhs = (pow(x, 3, p) + 7) % p
            y = pow(rhs, (p + 1) // 4, p)
            if (y * y) % p == rhs:
                for cand in (y, p - y):
                    if cand < scan.SHORT_COORD_THRESHOLD and (cand & 1) == 1:
                        found = (x, cand)
                        break
            x += 1
        fx, fy_odd = found
        key_odd = b"\x03" + fx.to_bytes(32, "big")
        key_even = b"\x02" + fx.to_bytes(32, "big")
        self.assertEqual(scan.secp256k1_decompress_coords(key_odd), (fx, fy_odd))
        self.assertEqual(scan.secp256k1_decompress_coords(key_even), (fx, p - fy_odd))
        self.assertLess(fy_odd, scan.SHORT_COORD_THRESHOLD)
        self.assertGreaterEqual(p - fy_odd, scan.SHORT_COORD_THRESHOLD)

    def test_uncompressed_keys(self):
        uncomp_g = b"\x04" + SECP256K1_GX.to_bytes(32, "big") + SECP256K1_GY.to_bytes(32, "big")
        self.assertTrue(scan.secp256k1_on_curve(uncomp_g))
        self.assertEqual(scan.secp256k1_decompress_coords(uncomp_g), (SECP256K1_GX, SECP256K1_GY))

        uncomp_short_y = (
            b"\x04"
            + SHORT_Y_NEG_X.to_bytes(32, "big")
            + SHORT_Y_NEG_Y.to_bytes(32, "big")
        )
        self.assertTrue(scan.secp256k1_on_curve(uncomp_short_y))
        coords = scan.secp256k1_decompress_coords(uncomp_short_y)
        self.assertEqual(coords, (SHORT_Y_NEG_X, SHORT_Y_NEG_Y))
        self.assertLess(coords[1], scan.SHORT_COORD_THRESHOLD)

    def test_off_curve_keys_including_33_zero_bytes(self):
        # 33 zero bytes: length matches compressed key, fails DecompressPubkey.
        zero33 = b"\x00" * 33
        self.assertIsNone(scan.secp256k1_decompress_coords(zero33))
        self.assertIs(scan.secp256k1_on_curve(zero33), False)

        # 33 bytes with invalid prefix byte (0x04 or 0x01).
        bad_prefix33 = b"\x04" + SECP256K1_GX.to_bytes(32, "big")
        self.assertIsNone(scan.secp256k1_decompress_coords(bad_prefix33))
        self.assertIs(scan.secp256k1_on_curve(bad_prefix33), False)

        # 33 bytes with x >= SECP256K1_P.
        max_x = b"\x02" + b"\xff" * 32
        self.assertIsNone(scan.secp256k1_decompress_coords(max_x))
        self.assertIs(scan.secp256k1_on_curve(max_x), False)

        eq_p = b"\x02" + scan.SECP256K1_P.to_bytes(32, "big")
        self.assertIsNone(scan.secp256k1_decompress_coords(eq_p))
        self.assertIs(scan.secp256k1_on_curve(eq_p), False)

        # 33 bytes with x < p but x^3 + 7 not a quadratic residue.
        non_res = b"\x02" + NON_RESIDUE_X.to_bytes(32, "big")
        self.assertIsNone(scan.secp256k1_decompress_coords(non_res))
        self.assertIs(scan.secp256k1_on_curve(non_res), False)

        # 65-byte uncompressed off-curve point.
        off_uncomp = (
            b"\x04"
            + SECP256K1_GX.to_bytes(32, "big")
            + (SECP256K1_GY + 1).to_bytes(32, "big")
        )
        self.assertIsNone(scan.secp256k1_decompress_coords(off_uncomp))
        self.assertIs(scan.secp256k1_on_curve(off_uncomp), False)

        # 65-byte uncompressed with out-of-field coordinate.
        oob_uncomp = b"\x04" + b"\xff" * 32 + SECP256K1_GY.to_bytes(32, "big")
        self.assertIsNone(scan.secp256k1_decompress_coords(oob_uncomp))
        self.assertIs(scan.secp256k1_on_curve(oob_uncomp), False)

    def test_bad_formats(self):
        for bad in (
            b"",
            b"\x02" * 32,
            b"\x02" * 34,
            b"\x04" + b"\x01" * 63,  # 64-byte truncated uncompressed key
            b"\x05" + SECP256K1_GX.to_bytes(32, "big") + SECP256K1_GY.to_bytes(32, "big"),
            b"not-a-key",
        ):
            self.assertIsNone(scan.secp256k1_decompress_coords(bad), bad)
            self.assertIsNone(scan.secp256k1_on_curve(bad), bad)


class ScanBlocksBridgeKeys(unittest.TestCase):
    def _valid_bridge_info(self):
        return {"decompressedTssECDSAPubKey": uncompressed_b64(SECP256K1_GX, SECP256K1_GY)}

    def test_short_x_and_short_y_and_normal_keys(self):
        short_y_b64 = base64.b64encode(
            b"\x02" + SHORT_Y_NEG_X.to_bytes(32, "big")
        ).decode()
        normal_y_same_x_b64 = base64.b64encode(
            b"\x03" + SHORT_Y_NEG_X.to_bytes(32, "big")
        ).decode()

        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [
                    make_bridge_key_block(VALID_COMPRESSED_B64, "b-normal"),
                    make_bridge_key_block(SHORT_X_COMPRESSED_B64, "b-short-x"),
                    make_bridge_key_block(short_y_b64, "b-short-y"),
                    make_bridge_key_block(normal_y_same_x_b64, "b-normal-y"),
                ],
            }
        }
        (momentums, blocks_read, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=2, to_h=2
        )
        self.assertTrue(ok)
        self.assertEqual(momentums, 1)
        self.assertEqual(blocks_read, 4)
        self.assertEqual(findings, 2)

        by_hash = {
            r["blockHash"]: r for r in records if r["case"] == "M-3-bridgeKey"
        }
        self.assertEqual(by_hash[wire_hash("b-normal")]["keyCheck"], "on-curve")
        self.assertFalse(by_hash[wire_hash("b-normal")]["shortCoord"])
        self.assertEqual(by_hash[wire_hash("b-normal")]["leadingZeroCoord"], {"x": False, "y": False})

        self.assertEqual(by_hash[wire_hash("b-short-x")]["keyCheck"], "on-curve")
        self.assertTrue(by_hash[wire_hash("b-short-x")]["shortCoord"])
        self.assertEqual(by_hash[wire_hash("b-short-x")]["leadingZeroCoord"], {"x": True, "y": False})

        self.assertEqual(by_hash[wire_hash("b-short-y")]["keyCheck"], "on-curve")
        self.assertTrue(by_hash[wire_hash("b-short-y")]["shortCoord"])
        self.assertEqual(by_hash[wire_hash("b-short-y")]["leadingZeroCoord"], {"x": False, "y": True})

        self.assertEqual(by_hash[wire_hash("b-normal-y")]["keyCheck"], "on-curve")
        self.assertFalse(by_hash[wire_hash("b-normal-y")]["shortCoord"])
        self.assertEqual(by_hash[wire_hash("b-normal-y")]["leadingZeroCoord"], {"x": False, "y": False})

        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["bridgeKeySends"], 4)
        self.assertEqual(summary["offCurveKeys"], 0)
        self.assertEqual(summary["unexpectedKeyFormats"], 0)
        self.assertEqual(summary["shortCoordKeys"], 2)
        self.assertEqual(summary["findings"], 2)

    def test_off_curve_33_zeros_and_unexpected_format(self):
        zero33_b64 = base64.b64encode(b"\x00" * 33).decode()
        bad32_b64 = base64.b64encode(b"\x02" * 32).decode()
        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [
                    make_bridge_key_block(zero33_b64, "b-zero33"),
                    make_bridge_key_block(bad32_b64, "b-bad32"),
                ],
            }
        }
        (_, _, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=2, to_h=2
        )
        self.assertTrue(ok)
        self.assertEqual(findings, 2)
        by_hash = {r["blockHash"]: r for r in records if r["case"] == "M-3-bridgeKey"}
        self.assertEqual(by_hash[wire_hash("b-zero33")]["keyCheck"], "OFF-CURVE")
        self.assertFalse(by_hash[wire_hash("b-zero33")]["shortCoord"])
        self.assertIsNone(by_hash[wire_hash("b-zero33")]["leadingZeroCoord"])
        self.assertEqual(by_hash[wire_hash("b-bad32")]["keyCheck"], "unexpected-key-format")
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["offCurveKeys"], 1)
        self.assertEqual(summary["unexpectedKeyFormats"], 1)
        self.assertEqual(summary["shortCoordKeys"], 0)
        self.assertEqual(summary["findings"], 2)

    def test_empty_bridge_key_is_an_unexpected_format_not_parse_failure(self):
        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [make_bridge_key_block("", "b-empty-key")],
            }
        }
        (_, _, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=2, to_h=2
        )
        self.assertTrue(ok)
        self.assertEqual(findings, 1)
        by_hash = {r["blockHash"]: r for r in records if r["case"] == "M-3-bridgeKey"}
        self.assertEqual(by_hash[wire_hash("b-empty-key")]["keyCheck"], "unexpected-key-format")
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["unexpectedKeyFormats"], 1)
        self.assertEqual(summary["parseFailures"], 0)

    def test_non_base64_bridge_key_is_parse_failure(self):
        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [make_bridge_key_block("!!!not-base64!!!", "b-badb64")],
            }
        }
        (_, _, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=2, to_h=2
        )
        self.assertFalse(ok)
        self.assertEqual(findings, 0)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["parseFailures"], 1)

    def test_bridge_key_with_crlf_matches_go_base64_decoder(self):
        # Go's base64.StdEncoding.DecodeString strips \r and \n; the scanner
        # must decode such a historical send cleanly rather than failing.
        with_crlf = VALID_COMPRESSED_B64[:12] + "\n" + VALID_COMPRESSED_B64[12:] + "\r\n"
        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [make_bridge_key_block(with_crlf, "b-crlf")],
            }
        }
        (_, _, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=2, to_h=2
        )
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        by_hash = {r["blockHash"]: r for r in records if r["case"] == "M-3-bridgeKey"}
        self.assertEqual(by_hash[wire_hash("b-crlf")]["keyCheck"], "on-curve")
        self.assertFalse(by_hash[wire_hash("b-crlf")]["shortCoord"])
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["parseFailures"], 0)


class ScanBlocksDataValidation(unittest.TestCase):
    def _valid_bridge_info(self):
        return {"decompressedTssECDSAPubKey": uncompressed_b64(
            SECP256K1_GX, SECP256K1_GY)}

    def test_missing_or_non_string_block_data_fails_integrity(self):
        invalid_values = (
            ("missing", ...),
            ("null", None),
            ("boolean", False),
            ("number", 0),
            ("list", []),
            ("object", {}),
        )
        for label, value in invalid_values:
            with self.subTest(value=label):
                block = make_plain_block(f"b-{label}-data")
                if value is ...:
                    del block["data"]
                else:
                    block["data"] = value
                pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")},
                             "blocks": [block]}}
                (_, _, findings, ok), records = run_scan_blocks(
                    pages, self._valid_bridge_info())
                self.assertFalse(ok)
                self.assertEqual(findings, 0)
                summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
                self.assertEqual(summary["status"], "FAIL")
                self.assertEqual(summary["parseFailures"], 1)

    def test_empty_string_block_data_remains_valid(self):
        pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")},
                     "blocks": [make_plain_block("b-empty-data")]}}
        (_, _, findings, ok), records = run_scan_blocks(
            pages, self._valid_bridge_info())
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["accountBlocksRead"], 1)
        self.assertEqual(summary["parseFailures"], 0)

    def test_non_alphabet_bytes_in_block_data_fail_integrity(self):
        block = make_bridge_key_block(VALID_COMPRESSED_B64, "b-bad-outer-data")
        encoded = block["data"]
        block["data"] = encoded[:12] + "!!!" + encoded[12:]
        pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")},
                     "blocks": [block]}}
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(
            SECP256K1_GX, SECP256K1_GY)}
        (_, _, findings, ok), records = run_scan_blocks(pages, info)
        self.assertFalse(ok)
        self.assertEqual(findings, 0)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["parseFailures"], 1)

    def test_crlf_in_outer_block_data_matches_go_decoder(self):
        block = make_bridge_key_block(VALID_COMPRESSED_B64, "b-outer-crlf")
        encoded = block["data"]
        block["data"] = encoded[:12] + "\r\n" + encoded[12:] + "\n"
        pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")},
                     "blocks": [block]}}
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(
            SECP256K1_GX, SECP256K1_GY)}
        (_, _, findings, ok), records = run_scan_blocks(pages, info)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["parseFailures"], 0)
        self.assertEqual(summary["bridgeKeySends"], 1)


class DetailedMomentumWireValidation(unittest.TestCase):
    def _valid_bridge_info(self):
        return {"decompressedTssECDSAPubKey": uncompressed_b64(
            SECP256K1_GX, SECP256K1_GY)}

    def _page(self):
        return {2: {
            "momentum": {"height": 2, "hash": wire_hash("mh2")},
            "blocks": [make_plain_block("wire-block")],
        }}

    def _run(self, pages, from_h=2, to_h=2):
        return run_scan_blocks(
            pages, self._valid_bridge_info(), from_h=from_h, to_h=to_h)

    @staticmethod
    def _summary(records):
        return [r for r in records if r["case"] == "M-3-blocks"][-1]

    def test_missing_or_non_list_blocks_fails_integrity(self):
        invalid_values = (
            ("missing", ...),
            ("null", None),
            ("boolean", False),
            ("number", 0),
            ("empty-string", ""),
            ("empty-object", {}),
            ("truthy-string", "not-a-list"),
            ("truthy-object", {"entry": "not-a-list"}),
        )
        for label, value in invalid_values:
            with self.subTest(value=label):
                page = self._page()
                if value is ...:
                    del page[2]["blocks"]
                else:
                    page[2]["blocks"] = value
                (_, _, findings, ok), records = self._run(page)
                summary = self._summary(records)
                self.assertFalse(ok)
                self.assertEqual(findings, 0)
                self.assertEqual(summary["status"], "FAIL")
                self.assertEqual(summary["momentumsRead"], 1)
                self.assertEqual(summary["accountBlocksRead"], 0)
                self.assertEqual(summary["parseFailures"], 1)

    def test_empty_blocks_list_remains_valid(self):
        page = self._page()
        page[2]["blocks"] = []
        (momentums, blocks_read, findings, ok), records = self._run(page)
        summary = self._summary(records)
        self.assertTrue(ok)
        self.assertEqual((momentums, blocks_read, findings), (1, 0, 0))
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["parseFailures"], 0)

    def test_non_dictionary_block_entry_fails_integrity(self):
        for value in (None, "not-an-object", 0, []):
            with self.subTest(value=value):
                page = self._page()
                page[2]["blocks"] = [value]
                (_, _, findings, ok), records = self._run(page)
                summary = self._summary(records)
                self.assertFalse(ok)
                self.assertEqual(findings, 0)
                self.assertEqual(summary["accountBlocksRead"], 0)
                self.assertEqual(summary["parseFailures"], 1)

    def test_malformed_bridge_filter_fields_fail_integrity(self):
        cases = []
        for label, value in (
            ("missing", ...), ("null", None), ("object", {}),
            ("number", 0), ("boolean", False), ("list", []),
        ):
            cases.append(("toAddress", label, value))
        for label, value in (
            ("missing", ...), ("null", None), ("string", "2"),
            ("boolean", False), ("list", []), ("float", 2.0),
        ):
            cases.append(("blockType", label, value))

        for field, label, value in cases:
            with self.subTest(field=field, value=label):
                page = self._page()
                block = make_bridge_key_block(VALID_COMPRESSED_B64, "filter-wire")
                if value is ...:
                    del block[field]
                else:
                    block[field] = value
                page[2]["blocks"] = [block]
                (_, _, findings, ok), records = self._run(page)
                summary = self._summary(records)
                self.assertFalse(ok)
                self.assertEqual(findings, 0)
                self.assertEqual(summary["status"], "FAIL")
                self.assertEqual(summary["bridgeKeySends"], 0)
                self.assertEqual(summary["parseFailures"], 1)

    def test_valid_non_bridge_fields_remain_valid(self):
        page = self._page()
        block = make_bridge_key_block(VALID_COMPRESSED_B64, "not-a-bridge-send")
        block["toAddress"] = "z1qrecipient"
        block["blockType"] = 1
        page[2]["blocks"] = [block]
        (_, _, findings, ok), records = self._run(page)
        summary = self._summary(records)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        self.assertEqual(summary["bridgeKeySends"], 0)
        self.assertEqual(summary["parseFailures"], 0)

    def test_detailed_hashes_must_be_32_byte_hex(self):
        invalid_values = (("missing", ...), ("null", None),
                          ("number", 0), ("short-string", "not-a-hash"))
        for target in ("momentum", "block"):
            for label, value in invalid_values:
                with self.subTest(target=target, value=label):
                    page = self._page()
                    obj = (page[2]["momentum"] if target == "momentum"
                           else page[2]["blocks"][0])
                    if value is ...:
                        del obj["hash"]
                    else:
                        obj["hash"] = value
                    (_, _, findings, ok), records = self._run(page)
                    summary = self._summary(records)
                    self.assertFalse(ok)
                    self.assertEqual(findings, 0)
                    self.assertEqual(summary["status"], "FAIL")
                    if target == "momentum":
                        self.assertEqual(summary["badPageCount"], 1)
                        self.assertEqual(summary["parseFailures"], 0)
                    else:
                        self.assertEqual(summary["badPageCount"], 0)
                        self.assertEqual(summary["parseFailures"], 1)

    def test_non_integer_intermediate_height_fails_integrity(self):
        pages = {
            2: {"momentum": {"height": 2.0, "hash": wire_hash("mh2")},
                "blocks": []},
            3: {"momentum": {"height": 3, "hash": wire_hash("mh3")},
                "blocks": []},
        }
        (_, _, findings, ok), records = self._run(pages, from_h=2, to_h=3)
        summary = self._summary(records)
        self.assertFalse(ok)
        self.assertEqual(findings, 0)
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["badPageCount"], 1)
        self.assertEqual(summary["parseFailures"], 0)

    def _run_with_first_more(self, first_more):
        pages = {
            2: {"momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": []},
            3: {"momentum": {"height": 3, "hash": wire_hash("mh3")},
                "blocks": []},
        }
        calls = []

        def fake_rpc(_endpoint, method, params=None):
            if method == "ledger.getDetailedMomentumsByHeight":
                calls.append(params)
                start = params[0]
                if start == 2:
                    return {"list": [pages[2]], "more": first_more}
                if start == 3:
                    # The production RPC may omit false.
                    return {"list": [pages[3]]}
                raise AssertionError(f"unexpected page: {params}")
            if method == "embedded.bridge.getBridgeInfo":
                return self._valid_bridge_info()
            raise AssertionError(f"unexpected RPC: {method}")

        buf = io.StringIO()
        with mock.patch.object(scan, "rpc", side_effect=fake_rpc):
            result = scan.scan_blocks("http://mock", 2, 3, buf)
        records = [json.loads(line) for line in buf.getvalue().splitlines()]
        return calls, result, records

    def test_non_boolean_more_fails_instead_of_continuing(self):
        calls, (_, _, findings, ok), records = self._run_with_first_more("false")
        summary = self._summary(records)
        self.assertFalse(ok)
        self.assertEqual(findings, 0)
        self.assertEqual(calls, [[2, 2]])
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["badPageCount"], 1)
        self.assertEqual(summary["shortRead"], True)
        self.assertEqual(summary["parseFailures"], 0)

    def test_true_more_allows_bounded_short_page(self):
        calls, (_, _, findings, ok), records = self._run_with_first_more(True)
        summary = self._summary(records)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        self.assertEqual(calls, [[2, 2], [3, 1]])
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["badPageCount"], 0)
        self.assertEqual(summary["shortRead"], False)
        self.assertEqual(summary["parseFailures"], 0)


class ScanBlocksLiveBridgeKey(unittest.TestCase):
    def _empty_page(self):
        return {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")}, "blocks": []}}

    def test_valid_65_byte_live_key(self):
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(SECP256K1_GX, SECP256K1_GY)}
        (_, _, findings, ok), records = run_scan_blocks(self._empty_page(), info)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        live = [r for r in records if r["case"] == "M-3-liveBridgeKey"]
        self.assertEqual(len(live), 1)
        self.assertEqual(live[0]["status"], "PASS")
        self.assertEqual(live[0]["keyCheck"], "valid")
        self.assertEqual(live[0]["byteLength"], 65)
        self.assertFalse(live[0]["finding"])
        self.assertFalse(live[0]["shortCoord"])
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["liveBridgeKeyCheck"], "valid")
        self.assertEqual(summary["liveBridgeKeyFindings"], 0)

    def test_valid_65_byte_padded_short_coord_live_key(self):
        # A properly left-padded 65-byte stored key whose X has a leading zero
        # byte is valid (length 65, 0x04 prefix, on-curve) -> 0 findings.
        x, y = scan.secp256k1_decompress_coords(base64.b64decode(SHORT_X_COMPRESSED_B64))
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(x, y)}
        (_, _, findings, ok), records = run_scan_blocks(self._empty_page(), info)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
        self.assertEqual(live["status"], "PASS")
        self.assertEqual(live["keyCheck"], "valid")
        self.assertEqual(live["byteLength"], 65)
        self.assertFalse(live["finding"])
        self.assertTrue(live["shortCoord"])
        self.assertEqual(live["leadingZeroCoord"], {"x": True, "y": False})

    def test_short_64_byte_live_key_is_finding(self):
        # Simulate unpadded storage of a leading-zero-X key: 0x04 || X[31] || Y[32].
        x, y = scan.secp256k1_decompress_coords(base64.b64decode(SHORT_X_COMPRESSED_B64))
        x_minimal = x.to_bytes((x.bit_length() + 7) // 8, "big")
        self.assertEqual(len(x_minimal), 31)
        raw64 = b"\x04" + x_minimal + y.to_bytes(32, "big")
        self.assertEqual(len(raw64), 64)
        info = {"decompressedTssECDSAPubKey": base64.b64encode(raw64).decode()}

        (_, _, findings, ok), records = run_scan_blocks(self._empty_page(), info)
        self.assertTrue(ok)
        self.assertEqual(findings, 1)
        live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
        self.assertEqual(live["keyCheck"], "invalid-length")
        self.assertEqual(live["byteLength"], 64)
        self.assertEqual(live["expectedLength"], 65)
        self.assertTrue(live["finding"])
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["liveBridgeKeyCheck"], "invalid-length")
        self.assertEqual(summary["liveBridgeKeyFindings"], 1)
        self.assertEqual(summary["findings"], 1)

    def test_empty_live_key_on_uninitialized_bridge_passes(self):
        info = {"decompressedTssECDSAPubKey": ""}
        (_, _, findings, ok), records = run_scan_blocks(self._empty_page(), info)
        self.assertTrue(ok)
        self.assertEqual(findings, 0)
        live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
        self.assertEqual(live["status"], "INFO")
        self.assertEqual(live["keyCheck"], "empty")
        self.assertEqual(live["byteLength"], 0)
        self.assertFalse(live["finding"])

    def test_invalid_prefix_off_curve_and_bad_base64_live_key(self):
        bad_prefix = base64.b64encode(
            b"\x02" + SECP256K1_GX.to_bytes(32, "big") + SECP256K1_GY.to_bytes(32, "big")
        ).decode()
        off_curve = uncompressed_b64(SECP256K1_GX, SECP256K1_GY + 1)

        for val, expected_check in (
            (bad_prefix, "invalid-prefix"),
            (off_curve, "OFF-CURVE"),
            ("!!!not-base64!!!", "invalid-base64"),
        ):
            (_, _, findings, ok), records = run_scan_blocks(
                self._empty_page(), {"decompressedTssECDSAPubKey": val}
            )
            self.assertTrue(ok, expected_check)
            self.assertEqual(findings, 1, expected_check)
            live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
            self.assertEqual(live["keyCheck"], expected_check)
            self.assertTrue(live["finding"])

    def test_malformed_bridge_info_response_fails_scan(self):
        for bad_info in (
            None,
            "not-a-dict",
            {},
            {"otherField": "value"},
            {"decompressedTssECDSAPubKey": None},
            {"decompressedTssECDSAPubKey": 123},
        ):
            (_, _, findings, ok), records = run_scan_blocks(self._empty_page(), bad_info)
            self.assertFalse(ok, f"expected FAIL for {bad_info!r}")
            self.assertEqual(findings, 0, f"expected 0 findings for {bad_info!r}")
            live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
            self.assertEqual(live["status"], "FAIL", f"{bad_info!r}")
            self.assertEqual(live["keyCheck"], "invalid-response", f"{bad_info!r}")
            summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
            self.assertEqual(summary["status"], "FAIL", f"{bad_info!r}")
            self.assertEqual(summary["parseFailures"], 1, f"{bad_info!r}")

    def test_bridge_info_rpc_error_fails_without_losing_summary(self):
        pages = self._empty_page()

        def fake_rpc(_endpoint, method, params=None):
            if method == "ledger.getDetailedMomentumsByHeight":
                start, count = params
                return {
                    "list": [pages[h] for h in range(start, start + count) if h in pages],
                    "more": False,
                }
            if method == "embedded.bridge.getBridgeInfo":
                raise RuntimeError("embedded.bridge.getBridgeInfo: method not found")
            raise AssertionError(f"unexpected rpc: {method}")

        buf = io.StringIO()
        with mock.patch.object(scan, "rpc", side_effect=fake_rpc):
            momentums, blocks_read, findings, ok = scan.scan_blocks(
                "http://127.0.0.1:0", 2, 2, buf
            )
        records = [json.loads(line) for line in buf.getvalue().splitlines() if line]
        self.assertFalse(ok)
        self.assertEqual(momentums, 1)
        self.assertEqual(blocks_read, 0)
        self.assertEqual(findings, 0)
        live = [r for r in records if r["case"] == "M-3-liveBridgeKey"][0]
        self.assertEqual(live["status"], "FAIL")
        self.assertEqual(live["keyCheck"], "rpc-error")
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["parseFailures"], 1)
        self.assertEqual(summary["liveBridgeKeyCheck"], "rpc-error")


class ScanBlocksDifficultyThresholds(unittest.TestCase):
    def test_difficulty_parse_failure_fails_scan(self):
        pages = {
            2: {
                "momentum": {"height": 2, "hash": wire_hash("mh2")},
                "blocks": [make_plain_block("d-bad", "not-a-number")],
            }
        }
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(SECP256K1_GX, SECP256K1_GY)}
        (_, _, findings, ok), records = run_scan_blocks(pages, info)
        self.assertFalse(ok)
        self.assertEqual(findings, 0)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "FAIL")
        self.assertEqual(summary["parseFailures"], 1)

    def test_difficulty_counters_and_boundaries(self):
        blocks = [
            make_plain_block("d-zero", "0"),
            make_plain_block("d-legacy-eq", str(scan.LEGACY_MAX_DIFFICULTY)),
            make_plain_block("d-legacy-plus1", str(scan.LEGACY_MAX_DIFFICULTY + 1)),
            make_plain_block("d-dp-eq", str(scan.DP_MAX_DIFFICULTY)),
            make_plain_block("d-dp-plus1", str(scan.DP_MAX_DIFFICULTY + 1)),
            make_plain_block("d-high-minus1", str(scan.HIGH_DIFF_THRESHOLD - 1)),
            make_plain_block("d-high-eq", str(scan.HIGH_DIFF_THRESHOLD)),
        ]
        pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")}, "blocks": blocks}}
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(SECP256K1_GX, SECP256K1_GY)}

        (momentums, blocks_read, findings, ok), records = run_scan_blocks(pages, info)
        self.assertTrue(ok)
        self.assertEqual(momentums, 1)
        self.assertEqual(blocks_read, len(blocks))
        # Only >= 2^63 counts as a #78 finding; DP/legacy cap crossings are visibility-only.
        self.assertEqual(findings, 1)

        high_entries = [r for r in records if r["case"] == "M-3-highDifficulty"]
        self.assertEqual([r["hash"] for r in high_entries], [wire_hash("d-high-eq")])

        dp_entries = [r for r in records if r["case"] == "M-3-aboveDpMaxDifficulty"]
        self.assertEqual(
            [r["hash"] for r in dp_entries],
            [wire_hash(label) for label in
             ("d-dp-plus1", "d-high-minus1", "d-high-eq")],
        )

        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["highDifficultyItems"], 1)
        self.assertEqual(summary["aboveDpMaxDifficulty"], 3)
        self.assertEqual(summary["aboveLegacyMaxDifficulty"], 5)
        self.assertEqual(len(summary["aboveLegacyMaxDifficultySample"]), 5)
        self.assertEqual(summary["maxDifficulty"], scan.HIGH_DIFF_THRESHOLD)
        self.assertEqual(summary["findings"], 1)


class DifficultyWireValidation(unittest.TestCase):
    def _scan(self, value, omit=False):
        block = make_plain_block("d-wire")
        if omit:
            del block["difficulty"]
        else:
            block["difficulty"] = value
        pages = {2: {"momentum": {"height": 2, "hash": wire_hash("mh2")}, "blocks": [block]}}
        info = {"decompressedTssECDSAPubKey": uncompressed_b64(SECP256K1_GX, SECP256K1_GY)}
        return run_scan_blocks(pages, info)

    def test_missing_null_negative_and_overflow_fail_integrity(self):
        for value, omit in ((None, True), (None, False), (-1, False), (2**64, False)):
            with self.subTest(value=value, omit=omit):
                (_, _, findings, ok), records = self._scan(value, omit)
                self.assertFalse(ok)
                self.assertEqual(findings, 0)
                summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
                self.assertEqual(summary["status"], "FAIL")
                self.assertEqual(summary["parseFailures"], 1)

    def test_maximum_uint64_is_valid_and_listed_as_a_finding(self):
        (_, _, findings, ok), records = self._scan(2**64 - 1)
        self.assertTrue(ok)
        self.assertEqual(findings, 1)
        summary = [r for r in records if r["case"] == "M-3-blocks"][-1]
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["maxDifficulty"], 2**64 - 1)
        self.assertEqual(summary["parseFailures"], 0)


class RpcEnvelopeValidation(unittest.TestCase):
    def _call(self, payload):
        response = io.BytesIO(json.dumps(payload).encode())
        with mock.patch.object(scan.urllib.request, "urlopen", return_value=response), \
                mock.patch.object(scan.time, "sleep"):
            return scan.rpc("http://mock", "ledger.getFrontierMomentum", retries=1)

    def test_error_null_is_not_an_rpc_error_answer(self):
        with self.assertRaises(ValueError):
            self._call({"jsonrpc": "2.0", "id": 1, "error": None})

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


class HeaderHashValidation(unittest.TestCase):
    HASHES = ["aa" * 32, "bb" * 32, "cc" * 32]

    def _walk(self, missing_at=None, heights=(2, 3, 4)):
        entries = []
        for i, height in enumerate(heights):
            entries.append({
                "height": height,
                "hash": None if i == missing_at else self.HASHES[i],
                "previousHash": "00" * 32 if i == 0 else self.HASHES[i - 1],
            })

        def fake_rpc(_endpoint, method, params=None):
            self.assertEqual(method, "ledger.getMomentumsByHeight")
            start, count = params
            self.assertEqual((start, count), (2, 3))
            return {"list": entries}

        buf = io.StringIO()
        with mock.patch.object(scan, "rpc", side_effect=fake_rpc):
            read, breaks, ok = scan.scan_headers("http://mock", 2, 4, buf)
        records = [json.loads(line) for line in buf.getvalue().splitlines()]
        return read, breaks, ok, records[-1]

    def test_missing_intermediate_hash_fails_the_scan(self):
        _read, breaks, ok, summary = self._walk(missing_at=1)
        self.assertFalse(ok)
        self.assertEqual(summary["status"], "FAIL")
        self.assertTrue(any(b.get("detail") == "missing or invalid momentum hash"
                            and b.get("atHeight") == 3 for b in breaks))

    def test_missing_terminal_hash_fails_the_scan(self):
        _read, _breaks, ok, summary = self._walk(missing_at=2)
        self.assertFalse(ok)
        self.assertEqual(summary["status"], "FAIL")

    def test_complete_hash_chain_still_passes(self):
        read, breaks, ok, summary = self._walk()
        self.assertTrue(ok)
        self.assertEqual((read, breaks), (3, []))
        self.assertEqual(summary["status"], "PASS")

    def test_non_integer_intermediate_height_fails(self):
        _read, breaks, ok, summary = self._walk(heights=(2, 3.0, 4))
        self.assertFalse(ok)
        self.assertEqual(summary["status"], "FAIL")
        self.assertTrue(any(b.get("detail") == "unexpected height in page"
                            and b.get("got") == 3.0 for b in breaks))


if __name__ == "__main__":
    unittest.main()
