"""EmuMovies over FTP: matching a platform folder and a file, finding a video in each quality, the login test, and fetching through the trailer code."""
import ftplib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from distill import emumovies as em
from distill import ftpclient
from distill import trailer as tr

CREDS = ("someone", "secret")


class FakeFtp:
    """Just enough of ftplib.FTP: folders from a dict of path -> [(name, 'dir' | 'file', size)]."""

    def __init__(self, tree):
        self.tree, self.closed = tree, False

    def mlsd(self, folder, facts=None):
        if folder not in self.tree:
            raise ftplib.error_perm("550 No such folder")
        for name, kind, size in self.tree[folder]:
            yield name, {"type": kind, "size": "" if size is None else str(size)}

    def retrlines(self, cmd, cb):
        raise ftplib.error_perm("550 No such folder")

    def quit(self):
        self.closed = True

    def close(self):
        self.closed = True


def tree():
    snaps = lambda tier, files: {  # noqa: E731
        f"/Official/Video Snaps ({tier})": [("Sega Saturn", "dir", None), ("Super Nintendo Entertainment System", "dir", None), ("Sony Playstation", "dir", None)],
        f"/Official/Video Snaps ({tier})/Sega Saturn": files,
    }
    t = {"/": [("Official", "dir", None), ("Submissions", "dir", None)]}
    t |= snaps("HD", [("NiGHTS into Dreams... (USA).mp4", "file", 30_000_000), ("Panzer Dragoon Saga (USA) (Disc 1).mp4", "file", 1)])
    t |= snaps("HQ", [("NiGHTS into Dreams... (USA).mp4", "file", 12_000_000), ("NiGHTS into Dreams... (Japan).mp4", "file", 11_000_000), ("readme.txt", "file", 3)])
    t |= snaps("SQ", [("NiGHTS into Dreams... (USA).mp4", "file", 4_000_000)])
    t["/Official/Video Snaps (HQ)/Sony Playstation"] = []
    return t


class Folders(unittest.TestCase):
    PLATFORMS = ["Sega Saturn", "Super Nintendo Entertainment System", "Sony Playstation", "Nintendo 64", "Sega Genesis", "Sony PSP", "NEC TurboGrafx-16"]

    def test_names(self):
        for system, folder in (("Sega Saturn", "Sega Saturn"), ("Nintendo 64", "Nintendo 64"), ("SNES", "Super Nintendo Entertainment System"),
                               ("PlayStation", "Sony Playstation"), ("Mega Drive", "Sega Genesis"), ("PSP", "Sony PSP"), ("TurboGrafx-16", "NEC TurboGrafx-16"),
                               ("Playstation", "Sony Playstation"), ("sega  saturn", "Sega Saturn")):
            self.assertEqual(em.system_folder(system, self.PLATFORMS), folder, system)

    def test_no_such_platform(self):
        self.assertIsNone(em.system_folder("Vectrex", self.PLATFORMS))
        self.assertIsNone(em.system_folder("Sega Saturn", []))


class Files(unittest.TestCase):
    FILES = [("NiGHTS into Dreams... (Japan).mp4", 1), ("NiGHTS into Dreams... (USA).mp4", 2), ("NiGHTS into Dreams... (Europe).mp4", 3), ("notes.txt", 9),
             ("Panzer Dragoon Saga (USA) (Disc 1).mp4", 4), ("Panzer Dragoon Saga (USA) (Disc 2).mp4", 5), ("Shining Force III (Japan) (Scenario 1).mp4", 6),
             ("Tomb Raider (USA).mp4", 7), ("Tomb Raider (Europe).mp4", 8)]

    def pick(self, *a):
        got = em.choose(*a, self.FILES)
        return got[0] if got else None

    def test_the_games_own_file_name_wins(self):
        self.assertEqual(self.pick("NiGHTS", "USA", "NiGHTS into Dreams... (Japan)"), "NiGHTS into Dreams... (Japan).mp4")

    def test_title_only_prefers_the_region_asked_for(self):
        self.assertEqual(self.pick("NiGHTS into Dreams...", "Japan", ""), "NiGHTS into Dreams... (Japan).mp4")
        self.assertEqual(self.pick("NiGHTS into Dreams...", "Europe", ""), "NiGHTS into Dreams... (Europe).mp4")

    def test_without_a_region_usa_then_world_then_europe(self):
        self.assertEqual(self.pick("NiGHTS into Dreams...", "", ""), "NiGHTS into Dreams... (USA).mp4")
        self.assertEqual(self.pick("Tomb Raider", "", ""), "Tomb Raider (USA).mp4")

    def test_a_region_not_there_falls_back(self):
        self.assertEqual(self.pick("Tomb Raider", "Australia", ""), "Tomb Raider (USA).mp4")

    def test_discs(self):
        self.assertEqual(self.pick("Panzer Dragoon Saga", "USA", ""), "Panzer Dragoon Saga (USA) (Disc 1).mp4")
        self.assertEqual(self.pick("Panzer Dragoon Saga", "USA", "Panzer Dragoon Saga (USA) (Disc 2)"), "Panzer Dragoon Saga (USA) (Disc 2).mp4")

    def test_a_close_spelling(self):
        self.assertEqual(self.pick("Shining Force 3", "Japan", ""), None)  # 3 is not III: not close enough to be sure
        self.assertEqual(self.pick("Shining Force III", "Japan", ""), "Shining Force III (Japan) (Scenario 1).mp4")
        self.assertEqual(self.pick("Tomb Raider!", "USA", ""), "Tomb Raider (USA).mp4")

    def test_nothing_that_fits(self):
        self.assertIsNone(self.pick("Virtua Fighter 2", "USA", ""))
        self.assertIsNone(self.pick("", "", ""))

    def test_only_videos_count(self):
        self.assertIsNone(em.choose("notes", "", "", [("notes.txt", 1)]))

    def test_the_and_ampersand(self):
        self.assertEqual(em.normalise("The Legend of Zelda (USA)"), em.normalise("Legend of Zelda"))
        self.assertEqual(em.normalise("Sonic & Knuckles"), em.normalise("Sonic and Knuckles"))


class Finding(unittest.TestCase):
    def setUp(self):
        self.tree = tree()
        p = mock.patch.object(ftpclient, "connect", lambda t, timeout=0: FakeFtp(self.tree))
        p.start()
        self.addCleanup(p.stop)

    def test_one_hit_in_each_quality_best_first(self):
        hits = em.find("NiGHTS into Dreams...", "Sega Saturn", "USA", "NiGHTS into Dreams... (USA)", CREDS)
        self.assertEqual([h.tier for h in hits], ["HD", "HQ", "SQ"])
        self.assertEqual(hits[1].path, "/Official/Video Snaps (HQ)/Sega Saturn/NiGHTS into Dreams... (USA).mp4")
        self.assertEqual(hits[1].size, 12_000_000)
        self.assertEqual({h.root for h in hits}, {"Official"})

    def test_only_the_tiers_that_have_it(self):
        hits = em.find("Panzer Dragoon Saga", "Sega Saturn", "USA", "", CREDS)
        self.assertEqual([h.tier for h in hits], ["HD"])

    def test_the_address_carries_no_login_and_reads_back(self):
        hit = em.find("NiGHTS into Dreams...", "Sega Saturn", "USA", "", CREDS)[0]
        self.assertNotIn("someone", hit.url)
        self.assertNotIn("secret", hit.url)
        self.assertTrue(hit.url.startswith("ftps://files2.emumovies.com:21/Official/Video%20Snaps%20(HD)/Sega%20Saturn/"))
        self.assertEqual(ftpclient.parse(hit.url, CREDS).path, hit.path)

    def test_submissions_only_when_official_has_none(self):
        self.tree["/Submissions/Video Snaps (HQ)"] = [("Sega Saturn", "dir", None)]
        self.tree["/Submissions/Video Snaps (HQ)/Sega Saturn"] = [("Tomb Raider (USA).mp4", "file", 5_000_000)]
        self.assertEqual([h.root for h in em.find("Tomb Raider", "Sega Saturn", "USA", "", CREDS)], ["Submissions"])
        self.assertEqual({h.root for h in em.find("NiGHTS into Dreams...", "Sega Saturn", "USA", "", CREDS)}, {"Official"})

    def test_no_platform_folder_or_no_login_finds_nothing(self):
        self.assertEqual(em.find("Doom", "Vectrex", "", "", CREDS), [])
        with mock.patch.object(em, "credentials", return_value=None):
            self.assertEqual(em.find("NiGHTS", "Sega Saturn"), [])

    def test_a_missing_folder_is_not_an_error(self):
        del self.tree["/Official/Video Snaps (SQ)/Sega Saturn"]
        self.assertEqual([h.tier for h in em.find("NiGHTS into Dreams...", "Sega Saturn", "USA", "", CREDS)], ["HD", "HQ"])

    def test_one_connection_is_used_and_closed(self):
        made = []
        with mock.patch.object(ftpclient, "connect", lambda t, timeout=0: made.append(FakeFtp(self.tree)) or made[-1]):
            em.find("NiGHTS into Dreams...", "Sega Saturn", "USA", "", CREDS)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].closed)


class Login(unittest.TestCase):
    def test_works(self):
        self.assertEqual(em.test_login("u", "p", lambda t: FakeFtp(tree())), "")

    def test_refused(self):
        def refuse(t):
            raise ftpclient.FtpError("530 Login incorrect", permanent=True)

        self.assertIn("didn't accept", em.test_login("u", "p", refuse))

    def test_unreachable(self):
        def down(t):
            raise ftpclient.FtpError("timed out")

        self.assertIn("Couldn't reach", em.test_login("u", "p", down))

    def test_signed_in_but_no_files(self):
        self.assertIn("membership", em.test_login("u", "p", lambda t: FakeFtp({"/": [("Welcome", "dir", None)]})))

    def test_credentials_need_both(self):
        with mock.patch.object(em.apikeys, "get", side_effect=lambda n: {"emumovies_user": "u"}.get(n, "")):
            self.assertIsNone(em.credentials())
        with mock.patch.object(em.apikeys, "get", side_effect=lambda n: {"emumovies_user": "u", "emumovies_pass": "p"}.get(n, "")):
            self.assertEqual(em.credentials(), ("u", "p"))


class ThroughTrailer(unittest.TestCase):
    def test_find_puts_emumovies_first_and_survives_a_dead_server(self):
        hit = em.Hit("HQ", "Official", "/Official/Video Snaps (HQ)/Sega Saturn/X.mp4", 5)
        with mock.patch.object(tr.emumovies, "credentials", return_value=CREDS), mock.patch.object(tr.emumovies, "find", return_value=[hit]), \
                mock.patch.object(tr.art, "trailers", return_value=["https://youtu.be/a"]):
            self.assertEqual(tr.find("X", "Sega Saturn"), [hit.url, "https://youtu.be/a"])
        with mock.patch.object(tr.emumovies, "credentials", return_value=CREDS), mock.patch.object(tr.emumovies, "find", side_effect=ftpclient.FtpError("down")), \
                mock.patch.object(tr.art, "trailers", return_value=["https://youtu.be/a"]):
            self.assertEqual(tr.find("X", "Sega Saturn"), ["https://youtu.be/a"])

    def test_no_login_means_no_ftp_attempt(self):
        with mock.patch.object(tr.emumovies, "credentials", return_value=None), mock.patch.object(tr.emumovies, "find") as f, \
                mock.patch.object(tr.art, "trailers", return_value=[]):
            tr.find("X", "Sega Saturn")
        f.assert_not_called()

    def test_labels(self):
        self.assertEqual(tr.label(em.url_for("/Official/Video Snaps (HQ)/Sega Saturn/X.mp4"), 1), "EmuMovies HQ")
        self.assertEqual(tr.label(em.url_for("/Submissions/Video Snaps (SQ)/Sega Saturn/X.mp4"), 2), "EmuMovies SQ, community")

    def test_download_over_ftp(self):
        class Stream:
            size = 40_000

            def __init__(self, url, rest=0, creds=None):
                Stream.seen = (url, creds)
                self.left = [b"v" * 20_000, b"v" * 20_000]

            def read(self, n=65536):
                return self.left.pop(0) if self.left else b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        folder = tr.make_temp()
        self.addCleanup(lambda: tr.discard(folder / "x"))
        url = em.url_for("/Official/Video Snaps (HQ)/Sega Saturn/X.mp4")
        with mock.patch.object(tr.ftpclient, "FtpStream", Stream), mock.patch.object(tr.emumovies, "credentials", return_value=CREDS):
            got = tr.download(url, folder)
        self.assertEqual((got.name, got.stat().st_size), ("trailer.mp4", 40_000))
        self.assertEqual(Stream.seen, (url, CREDS))

    def test_a_refused_ftp_download_says_so(self):
        folder = tr.make_temp()
        self.addCleanup(lambda: tr.discard(folder / "x"))
        with mock.patch.object(tr.ftpclient, "FtpStream", side_effect=ftpclient.FtpError("550 denied", permanent=True)), \
                mock.patch.object(tr.emumovies, "credentials", return_value=CREDS):
            with self.assertRaisesRegex(tr.TrailerError, "EmuMovies couldn't send it"):
                tr.download(em.url_for("/Official/x.mp4"), folder)

class RealServerNames(unittest.TestCase):
    """The folder and file names EmuMovies really uses (from the server): every platform folder carries '(Video Snaps)(tier)(EM version)' tags."""

    def _tree(self):
        t = {"/": [("Official", "dir", None), ("Submissions", "dir", None)]}
        for tier, tag, size in (("SQ", "(SQ)(EM 1.5)", 2_300_000), ("HQ", "(HQ)(EM 1.5)", 8_590_000), ("HD", "(HD)(EM WIP)", 60_810_000)):
            base = f"/Official/Video Snaps ({tier})"
            folder = f"Sega Dreamcast (Video Snaps){tag}"
            t[base] = [(folder, "dir", None), (f"Sega Saturn (Video Snaps){tag}", "dir", None)]
            t[f"{base}/{folder}"] = [("Rayman 2 - The Great Escape (USA).mp4", "file", size)]
        return t

    def test_the_tagged_platform_folder_is_found(self):
        folders = ["Sega Dreamcast (Video Snaps)(SQ)(EM 1.5)", "Sega Saturn (Video Snaps)(SQ)(EM 1.5)", "Sony Playstation (Video Snaps)(SQ)(EM 1.5)"]
        for system in ("Sega Dreamcast", "Dreamcast", "sega  dreamcast"):
            self.assertEqual(em.system_folder(system, folders), folders[0], system)
        self.assertIsNone(em.system_folder("Nintendo 64", folders))

    def test_rayman_2_is_found_in_every_quality(self):
        fake = FakeFtp(self._tree())
        with em.Session(CREDS, connect=lambda _t: fake) as s:
            hits = em.find("Rayman 2: The Great Escape", "Sega Dreamcast", "USA", "Rayman 2 - The Great Escape (USA)", CREDS, s)
        self.assertEqual([h.tier for h in hits], ["HD", "HQ", "SQ"])
        self.assertEqual(hits[2].path, "/Official/Video Snaps (SQ)/Sega Dreamcast (Video Snaps)(SQ)(EM 1.5)/Rayman 2 - The Great Escape (USA).mp4")
        self.assertEqual(hits[2].size, 2_300_000)

    def test_it_talks_explicit_tls_on_port_21(self):
        self.assertTrue(em.target(CREDS).secure)
        self.assertEqual((em.target(CREDS).host, em.target(CREDS).port), ("files2.emumovies.com", 21))
        self.assertTrue(em.url_for("/Official/x.mp4").startswith("ftps://files2.emumovies.com:21/"))
        self.assertTrue(ftpclient.parse("ftp://files2.emumovies.com:21/Official/x.mp4", CREDS).secure)  # an address saved before the change
        self.assertFalse(ftpclient.parse("ftp://example.com/x.mp4").secure)

    def test_a_certificate_for_another_name_is_tolerated_for_emumovies_only(self):
        import ssl
        calls = []

        class Fake(ftplib.FTP_TLS):
            def connect(self, host="", port=0, *a, **k):
                calls.append((self.context.check_hostname, self.context.verify_mode))
                if len(calls) == 1 and self.context.check_hostname:
                    raise ssl.SSLCertVerificationError("Hostname mismatch")
                raise ftplib.error_perm("530 stop here")

        with mock.patch.object(ftpclient.ftplib, "FTP_TLS", Fake):
            with self.assertRaises(ftpclient.FtpError):
                ftpclient.connect(em.target(CREDS))
            self.assertEqual(calls[0], (False, ssl.CERT_REQUIRED))  # EmuMovies: name check off, chain still checked
            calls.clear()
            with self.assertRaises(ftpclient.FtpError):
                ftpclient.connect(ftpclient.parse("ftps://example.com/", CREDS))
            self.assertEqual(calls, [(True, ssl.CERT_REQUIRED)])  # any other server: full checks, one try



if __name__ == "__main__":
    unittest.main()
