"""Ryubing LDN parties: the passphrase, the manifest of a player's files, the invite code, the comparison, and the settings change that is
put back afterwards (ldnparty.py). Files are made in a temporary folder; no Qt, no network."""
from __future__ import annotations

import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401

from distill import ldnparty as lp

TID = "0100ABC001234000"
UPD = "0100ABC001234800"


def make_nsp(path: Path, ticket_title_id: str = "", sig_type: int = 0x010004) -> Path:
    """A minimal NSP: a PFS0 holding a .tik (when a title id is given) and a stand-in .nca."""
    files = []
    if ticket_title_id:
        space = lp._SIG_SPACE[sig_type]
        body = bytearray(0x200)
        rights = bytes.fromhex(ticket_title_id) + bytes(7) + b"\x01"
        at = lp._RIGHTS_ID_AT
        body[at:at + 16] = rights
        files.append(("abc.tik", struct.pack("<I", sig_type) + bytes(space) + bytes(body)))
    files.append(("a.nca", b"x" * 100))
    table = b"".join(n.encode() + b"\0" for n, _ in files)
    entries, offset, at = b"", 0, 0
    for name, data in files:
        entries += struct.pack("<QQII", offset, len(data), at, 0)
        offset += len(data)
        at += len(name) + 1
    path.write_bytes(b"PFS0" + struct.pack("<III", len(files), len(table), 0) + entries + table + b"".join(d for _, d in files))
    return path


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def file(self, name: str, data: bytes = b"data", where: Path | None = None) -> Path:
        p = (where or self.dir) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


class PassphraseTests(unittest.TestCase):
    def test_new_passphrases_are_private_and_different(self):
        a, b = lp.new_passphrase(), lp.new_passphrase()
        self.assertTrue(lp.valid_passphrase(a))
        self.assertNotEqual(a, b)

    def test_only_the_private_form_is_valid(self):
        for bad in ("", "hello", "Ryujinx-1234567", "Ryujinx-123456789", "Ryujinx-zzzzzzzz", "ryujinx-12345678x"):
            self.assertFalse(lp.valid_passphrase(bad), bad)
        self.assertTrue(lp.valid_passphrase("Ryujinx-0a1B2c3D"))


class NameTagTests(unittest.TestCase):
    def test_reads_title_id_and_version(self):
        self.assertEqual(lp.name_tags(f"Game [{TID.lower()}][v131072].nsp"), (TID, "131072"))
        self.assertEqual(lp.name_tags("Game.nsp"), ("", ""))
        self.assertEqual(lp.name_tags(f"Game [{TID}].xci"), (TID, ""))

    def test_an_update_belongs_to_its_game(self):
        self.assertEqual(lp.base_title_id(UPD), TID)
        self.assertEqual(lp.base_title_id(TID), TID)
        self.assertEqual(lp.base_title_id(""), "")


class TicketTests(TempCase):
    def test_the_ticket_layout_matches_the_known_rights_id_offset(self):
        self.assertEqual(4 + lp._SIG_SPACE[0x010004] + lp._RIGHTS_ID_AT, 0x2A0)  # where an RSA-2048 ticket keeps its rights id

    def test_reads_the_title_id_from_a_ticket(self):
        for sig in (0x010004, 0x010001, 0x010003):
            nsp = make_nsp(self.dir / f"g{sig}.nsp", TID, sig)
            self.assertEqual(lp.nsp_title_id(nsp), TID, hex(sig))

    def test_no_ticket_or_not_an_nsp_gives_nothing(self):
        self.assertEqual(lp.nsp_title_id(make_nsp(self.dir / "a.nsp")), "")
        self.assertEqual(lp.nsp_title_id(self.file("b.nsp", b"not a pfs0 at all......")), "")
        self.assertEqual(lp.nsp_title_id(self.dir / "missing.nsp"), "")
        self.assertEqual(lp.nsp_title_id(self.file("c.nsp", b"PFS0" + struct.pack("<III", 999999, 0, 0))), "")

    def test_describe_file_prefers_the_name_and_falls_back_to_the_ticket(self):
        named = lp.describe_file(self.file(f"G [{TID}][v65536].nsp"), read_ticket=True)
        self.assertEqual((named.title_id, named.version), (TID, "65536"))
        bare = lp.describe_file(make_nsp(self.dir / "Bare.nsp", TID), read_ticket=True)
        self.assertEqual(bare.title_id, TID)
        self.assertEqual(lp.describe_file(make_nsp(self.dir / "Bare2.nsp", TID)).title_id, "")  # not asked to read it

    def test_an_unreadable_file_is_a_party_error(self):
        with self.assertRaises(lp.PartyError):
            lp.describe_file(self.dir / "nope.nsp")

    def test_the_same_bytes_give_the_same_fingerprint(self):
        a = lp.describe_file(self.file("a.nsp", b"x" * 5000))
        b = lp.describe_file(self.file("b.nsp", b"x" * 5000))
        c = lp.describe_file(self.file("c.nsp", b"y" * 5000))
        self.assertEqual(a.fp, b.fp)
        self.assertNotEqual(a.fp, c.fp)
        self.assertNotIn(str(self.dir), a.name)


class RyubingDataTests(TempCase):
    def setUp(self):
        super().setUp()
        self.data = self.dir / "Ryujinx"
        self.upd = self.file(f"Game [{UPD}][v131072].nsp", b"u" * 100, self.dir / "up")
        self.dlc = self.file(f"Dlc [0100ABC001235001].nsp", b"d" * 100, self.dir / "dlc")
        gdir = self.data / "games" / TID.lower()
        gdir.mkdir(parents=True)
        (gdir / "updates.json").write_text(json.dumps({"selected": str(self.upd), "paths": [str(self.upd)]}))
        (gdir / "dlc.json").write_text(json.dumps([
            {"path": str(self.dlc), "dlc_nca_list": [{"path": "x.nca", "title_id": 1, "is_enabled": True}]},
            {"path": str(self.dir / "gone.nsp"), "dlc_nca_list": []},
            {"path": str(self.upd), "dlc_nca_list": [{"is_enabled": False}]},
            "junk"]))

    def test_finds_the_selected_update_whatever_the_case_of_the_id(self):
        self.assertEqual(lp.installed_update(self.data, TID), self.upd)  # the folder is lower case, the id upper
        self.assertIsNone(lp.installed_update(self.data, "0100000000000000"))

    def test_lists_only_enabled_dlc_that_exists(self):
        self.assertEqual(lp.installed_dlc(self.data, TID), [self.dlc])

    def test_a_missing_or_broken_file_is_nothing(self):
        (self.data / "games" / TID.lower() / "dlc.json").write_text("{not json")
        self.assertEqual(lp.installed_dlc(self.data, TID), [])
        (self.data / "games" / TID.lower() / "updates.json").write_text("[]")
        self.assertIsNone(lp.installed_update(self.data, TID))

    def test_mods_are_listed_with_a_digest_and_switched_off_ones_left_out(self):
        base = self.data / "mods" / "contents" / TID.lower()
        self.file("romfs/a.bin", b"1", base / "60fps")
        self.file("romfs/a.bin", b"1234", base / "hd")
        sd = self.data / "sdcard" / "atmosphere" / "contents" / TID.lower()
        self.file("exefs/b.ips", b"z", sd / "cheat")
        names = [m.split(":")[0] for m in lp.installed_mods(self.data, TID)]
        self.assertEqual(sorted(names), ["60fps", "cheat", "hd"])
        (self.data / "games" / TID.lower() / "mods.json").write_text(json.dumps({"mods": [{"name": "HD", "enabled": False}]}))
        self.assertEqual(sorted(m.split(":")[0] for m in lp.installed_mods(self.data, TID)), ["60fps", "cheat"])

    def test_a_mod_with_other_files_has_another_digest(self):
        a = self.file("romfs/a.bin", b"1", self.dir / "m1")
        b = self.file("romfs/a.bin", b"12", self.dir / "m2")
        self.assertNotEqual(lp._mod_digest(self.dir / "m1"), lp._mod_digest(self.dir / "m2"))
        self.assertEqual(lp._mod_digest(self.dir / "m1"), lp._mod_digest(self.dir / "m1"))
        self.assertTrue(a.exists() and b.exists())

    def test_the_manifest_collects_it_all(self):
        game = self.file(f"Game [{TID}][v0].nsp", b"g" * 100, self.dir / "g")
        m = lp.build_manifest(game, "Game", self.data, "1.3.3")
        self.assertEqual((m.title, m.title_id, m.build), ("Game", TID, "1.3.3"))
        self.assertEqual(m.update.version, "131072")
        self.assertEqual(m.version, "131072")  # the update's version is the one played
        self.assertEqual([f.title_id for f in m.dlc], ["0100ABC001235001"])

    def test_no_data_folder_means_just_the_game(self):
        game = self.file(f"Game [{TID}][v65536].nsp")
        m = lp.build_manifest(game, "Game")
        self.assertIsNone(m.update)
        self.assertEqual((m.dlc, m.mods, m.version), ((), (), "65536"))


class DataDirTests(TempCase):
    def test_a_portable_folder_wins(self):
        exe = self.dir / "Ryubing" / "Ryujinx.exe"
        (exe.parent / "portable").mkdir(parents=True)
        self.assertEqual(lp.data_dir(exe), exe.parent / "portable")

    def test_find_config_ignores_case(self):
        self.file("config.JSON", b"{}", self.dir / "d")
        self.assertEqual(lp.find_config(self.dir / "d").name, "config.JSON")
        self.assertIsNone(lp.find_config(self.dir / "none"))
        self.assertIsNone(lp.find_config(None))


def manifest(title="Game", base="65536", update="", dlc=(), mods=(), build="1.3.3", ext=".nsp", data=b"g"):
    g = lp.FileInfo(f"{title}{ext}", len(data), "fp-" + data.decode(), TID, base)
    u = lp.FileInfo("up.nsp", 1, "fp-up" + update, UPD, update) if update else None
    return lp.Manifest(title, TID, g, u, tuple(dlc), tuple(mods), build)


def levels(findings):
    return [(f.level, f.what) for f in findings]


class CompareTests(unittest.TestCase):
    def test_identical_files_are_ready(self):
        got = lp.compare(manifest(), manifest())
        self.assertTrue(lp.ready(got))
        self.assertEqual(levels(got), [("ok", "game")])

    def test_not_owning_the_game_stops_it(self):
        got = lp.compare(manifest(), None)
        self.assertFalse(lp.ready(got))
        self.assertIn("don't have", got[0].text)

    def test_another_game_stops_it(self):
        other = lp.Manifest("Other", "0100FFFF00000000", lp.FileInfo("o.nsp", 1, "x", "0100FFFF00000000", "0"))
        self.assertFalse(lp.ready(lp.compare(manifest(), other)))

    def test_different_base_versions_stop_it(self):
        got = lp.compare(manifest(base="196608", data=b"a"), manifest(base="131072", data=b"b"))
        self.assertFalse(lp.ready(got))
        self.assertIn("v196608", got[0].text)
        self.assertIn("v131072", got[0].text)

    def test_a_missing_update_stops_it_and_says_which(self):
        got = lp.compare(manifest(update="131072"), manifest())
        self.assertFalse(lp.ready(got))
        self.assertTrue(any(f.what == "update" and "v131072" in f.text for f in got))

    def test_an_update_the_host_lacks_stops_it_too(self):
        self.assertFalse(lp.ready(lp.compare(manifest(), manifest(update="131072"))))

    def test_different_update_versions_stop_it(self):
        got = lp.compare(manifest(update="196608"), manifest(update="131072", data=b"other"))
        self.assertFalse(lp.ready(got))

    def test_with_matching_updates_the_base_dump_does_not_matter(self):
        host, mine = manifest(update="131072", ext=".nsp", data=b"a"), manifest(update="131072", ext=".xci", data=b"b", base="0")
        self.assertTrue(lp.ready(lp.compare(host, mine)))

    def test_another_dump_of_one_version_is_fine_but_a_modified_one_is_a_warning(self):
        info = lp.compare(manifest(data=b"a", ext=".nsp"), manifest(data=b"b", ext=".xci"))
        self.assertTrue(lp.ready(info))
        self.assertEqual(info[0].level, "info")
        warn = lp.compare(manifest(data=b"a"), manifest(data=b"b"))
        self.assertTrue(lp.ready(warn))
        self.assertEqual(warn[0].level, "warn")

    def test_unreadable_versions_cannot_be_confirmed(self):
        got = lp.compare(manifest(base="", data=b"a"), manifest(base="", data=b"b"))
        self.assertEqual(got[0].level, "warn")
        self.assertIn("can't be read", got[0].text)

    def test_dlc_and_mods_and_build(self):
        d1 = lp.FileInfo("D1.nsp", 1, "f1", "0100ABC001235001")
        d2 = lp.FileInfo("D2.nsp", 1, "f2", "0100ABC001236001")
        got = lp.compare(manifest(dlc=[d1], mods=["a:1"], build="1.3.3"), manifest(dlc=[d2], mods=[], build="1.3.1"))
        self.assertTrue(lp.ready(got))  # none of these stop a session; they are warnings
        kinds = {(f.level, f.what) for f in got}
        self.assertTrue({("warn", "dlc"), ("info", "dlc"), ("warn", "mods"), ("info", "build")} <= kinds)
        self.assertEqual(got[0].level, "warn")  # worst first

    def test_same_dlc_with_other_bytes_is_a_warning(self):
        a = lp.FileInfo("D.nsp", 1, "f1", "0100ABC001235001")
        b = lp.FileInfo("D.nsp", 1, "f2", "0100ABC001235001")
        self.assertTrue(any(f.what == "dlc" and f.level == "warn" for f in lp.compare(manifest(dlc=[a]), manifest(dlc=[b]))))


class InviteTests(unittest.TestCase):
    def invite(self):
        dlc = lp.FileInfo("Dlc é.nsp", 9, "fd", "0100ABC001235001", "")
        return lp.Invite("Ryujinx-0a1b2c3d", manifest(update="131072", dlc=[dlc], mods=["m:abc"]), 1700000000.0)

    def test_round_trip(self):
        inv = self.invite()
        back = lp.decode_invite(lp.encode_invite(inv))
        self.assertEqual(back, inv)

    def test_the_code_is_one_line_with_the_tag(self):
        code = lp.encode_invite(self.invite())
        self.assertTrue(code.startswith("DPARTY1."))
        self.assertNotRegex(code, r"\s")

    def test_pasting_from_a_chat_still_works(self):
        code = lp.encode_invite(self.invite())
        wrapped = "\n".join(code[i:i + 40] for i in range(0, len(code), 40))
        for text in (wrapped, f'"{code}"', f"<{code}>", f"  {code}  \n"):
            self.assertEqual(lp.decode_invite(text), self.invite())

    def test_a_typo_is_caught(self):
        code = lp.encode_invite(self.invite())
        i = len("DPARTY1.") + 10
        broken = code[:i] + ("A" if code[i] != "A" else "B") + code[i + 1:]
        with self.assertRaisesRegex(lp.PartyError, "typo"):
            lp.decode_invite(broken)
        with self.assertRaises(lp.PartyError):
            lp.decode_invite(code[:-12])

    def test_other_text_is_refused_kindly(self):
        for text in ("", "hello", "DPARTY1.", "DPARTY1.abc", "DPARTY1.abc.def.ghi", "DPARTY2.abc.00000000"):
            with self.assertRaises(lp.PartyError, msg=text):
                lp.decode_invite(text)

    def test_a_public_passphrase_is_never_encoded_or_accepted(self):
        with self.assertRaises(lp.PartyError):
            lp.encode_invite(lp.Invite("open", manifest()))
        body = lp.base64.urlsafe_b64encode(lp.zlib.compress(json.dumps({"v": 1, "p": "open", "m": lp.manifest_to_json(manifest())}).encode())).decode().rstrip("=")
        with self.assertRaisesRegex(lp.PartyError, "private"):
            lp.decode_invite(f"DPARTY1.{body}.{lp._crc(body)}")

    def test_a_valid_checksum_on_junk_is_still_an_error(self):
        body = lp.base64.urlsafe_b64encode(lp.zlib.compress(b'{"v":1,"p":"Ryujinx-0a1b2c3d","m":{"t":5}}')).decode().rstrip("=")
        with self.assertRaises(lp.PartyError):
            lp.decode_invite(f"DPARTY1.{body}.{lp._crc(body)}")

    def test_no_folder_of_the_hosts_is_in_the_invite(self):
        game = lp.describe_file(Path(__file__))
        text = lp.encode_invite(lp.Invite("Ryujinx-0a1b2c3d", lp.Manifest("T", TID, game)))
        raw = lp.zlib.decompress(lp.base64.urlsafe_b64decode(text.split(".")[1] + "==")).decode()
        self.assertNotIn(str(Path(__file__).parent), raw)


class RankGamesTests(unittest.TestCase):
    def test_title_id_in_the_name_settles_it(self):
        want = manifest(title="Super Thing Deluxe")
        cands = [("/g/Super Thing.nsp", "Super Thing"), (f"/g/Whatever [{TID}][v0].nsp", "Whatever")]
        self.assertEqual(lp.rank_games(cands, want)[0], 1)

    def test_a_close_title_is_found_and_a_far_one_is_not(self):
        want = manifest(title="Mario Kart 8 Deluxe")
        cands = [("/g/a.nsp", "Mario Kart 8 Deluxe (EU)"), ("/g/b.nsp", "Zelda"), ("/g/c.nsp", "mario kart 8 deluxe")]
        self.assertEqual(lp.rank_games(cands, want), [0, 2])  # equally close: in library order
        self.assertEqual(lp.rank_games([("/g/b.nsp", "Zelda")], want), [])


class ConfigTests(TempCase):
    PASS = "Ryujinx-0a1b2c3d"

    def config(self, **kw):
        base = {"version": 60, "multiplayer_mode": 0, "multiplayer_ldn_passphrase": "", "enable_internet_access": True,
                "enable_vsync": False, "res_scale": 1}
        base.update(kw)
        p = self.dir / "Config.json"
        p.write_text(json.dumps(base, indent=2), encoding="utf-8")
        return p

    def test_sets_what_the_ldn_guide_says(self):
        p = self.config()
        pend = lp.apply_party(p, self.PASS)
        got = json.loads(p.read_text())
        self.assertEqual((got["multiplayer_mode"], got["multiplayer_ldn_passphrase"]), (1, self.PASS))
        self.assertEqual((got["enable_internet_access"], got["enable_vsync"]), (False, True))
        self.assertEqual(got["res_scale"], 1)  # nothing else is touched
        self.assertEqual(set(pend.applied), {"multiplayer_mode", "multiplayer_ldn_passphrase", "enable_internet_access", "enable_vsync"})

    def test_a_mode_written_as_a_name_is_written_as_a_name(self):
        p = self.config(multiplayer_mode="Disabled")
        lp.apply_party(p, self.PASS)
        self.assertEqual(json.loads(p.read_text())["multiplayer_mode"], "LdnRyu")

    def test_settings_already_right_are_not_rewritten(self):
        p = self.config(multiplayer_mode=1, multiplayer_ldn_passphrase=self.PASS, enable_internet_access=False, enable_vsync=True)
        before = p.read_text()
        pend = lp.apply_party(p, self.PASS)
        self.assertEqual((pend.applied, p.read_text()), ({}, before))

    def test_keys_a_build_does_not_have_are_not_invented(self):
        p = self.dir / "Config.json"
        p.write_text(json.dumps({"multiplayer_mode": 0}))
        lp.apply_party(p, self.PASS)
        got = json.loads(p.read_text())
        self.assertNotIn("enable_vsync", got)
        self.assertNotIn("enable_internet_access", got)
        self.assertEqual(got["multiplayer_ldn_passphrase"], self.PASS)

    def test_restore_puts_it_all_back(self):
        p = self.config(multiplayer_ldn_passphrase="old")
        original = json.loads(p.read_text())
        pend = lp.apply_party(p, self.PASS)
        self.assertTrue(lp.restore(pend))
        self.assertEqual(json.loads(p.read_text()), original)

    def test_restore_removes_a_key_it_added(self):
        p = self.dir / "Config.json"
        p.write_text(json.dumps({"multiplayer_mode": 0}))
        pend = lp.apply_party(p, self.PASS)
        lp.restore(pend)
        self.assertEqual(json.loads(p.read_text()), {"multiplayer_mode": 0})

    def test_a_setting_changed_in_the_meantime_is_left_alone(self):
        p = self.config()
        pend = lp.apply_party(p, self.PASS)
        cfg = json.loads(p.read_text())
        cfg["enable_vsync"] = False  # the person turned it off again while playing
        cfg["res_scale"] = 3
        p.write_text(json.dumps(cfg))
        lp.restore(pend)
        got = json.loads(p.read_text())
        self.assertEqual((got["enable_vsync"], got["res_scale"]), (False, 3))
        self.assertEqual(got["multiplayer_mode"], 0)

    def test_pending_survives_a_restart(self):
        p = self.config()
        pend = lp.apply_party(p, self.PASS)
        again = lp.Pending.from_json(pend.to_json())
        self.assertEqual(again, pend)
        self.assertTrue(lp.restore(again))
        self.assertIsNone(lp.Pending.from_json("garbage"))
        self.assertIsNone(lp.Pending.from_json(""))
        self.assertIsNone(lp.Pending.from_json('{"path": 1}'))

    def test_restoring_twice_or_with_the_file_gone_is_harmless(self):
        p = self.config()
        pend = lp.apply_party(p, self.PASS)
        self.assertTrue(lp.restore(pend))
        self.assertFalse(lp.restore(pend))
        p.unlink()
        self.assertFalse(lp.restore(pend))

    def test_a_bad_file_or_passphrase_is_a_party_error(self):
        p = self.dir / "Config.json"
        p.write_text("{nope")
        with self.assertRaises(lp.PartyError):
            lp.apply_party(p, self.PASS)
        p.write_text("[]")
        with self.assertRaises(lp.PartyError):
            lp.apply_party(p, self.PASS)
        with self.assertRaises(lp.PartyError):
            lp.apply_party(self.config(), "open")

    def test_a_bom_and_a_backup(self):
        p = self.dir / "Config.json"
        p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"multiplayer_mode": 0}).encode())
        lp.apply_party(p, self.PASS)
        self.assertTrue((self.dir / "Config.distill-backup.json").is_file())
        self.assertEqual(os.listdir(self.dir).count("Config.json.distill-tmp"), 0)


if __name__ == "__main__":
    unittest.main()
