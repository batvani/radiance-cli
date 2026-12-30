"""python3 -m unittest discover tests     No GPU, Docker or model needed.

RADIANCE_BIN=/path/to/radiance makes the config checks use a real radiance binary (a CPU-only build is enough).
"""
import argparse, hashlib, json, os, pty, select, shutil, signal, socket, subprocess, sys, tempfile, time, unittest, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_cli

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="radiance-test-")
        self.home = self.dir + "/home"
        self.models = self.home + "/Models"
        os.makedirs(self.models)
        self.model("qwen4-35b-test.rad")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "FAKE_"))}
        self.env.update(HOME=self.home, FAKE_DIR=self.dir, FAKE_PORT=str(port), PYTHON=sys.executable, WAYLAND_DISPLAY="test", TERM="xterm",
                        PATH=HERE + "/fakebin:" + os.environ["PATH"])

    def tearDown(self):
        subprocess.run(["docker", "stop", "x"], env=dict(self.env, FAKE_MODE=""), capture_output=True)
        shutil.rmtree(self.dir)

    def model(self, name):
        with open(self.models + "/" + name, "wb") as f:
            f.write(b"\0" * 1024)

    def cli(self, *args, code=0, **env):
        r = subprocess.run(["radiance", *args], env=dict(self.env, **env), text=True, capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def path(self, p):
        return self.home + "/" + p

    def config_file(self):
        """The config file of the active model."""
        with open(self.path(".config/radiance/settings.json")) as f:
            return self.path(".config/radiance/") + run_cli.load().state_name(json.load(f)["active"]) + ".yaml"

    def config(self):
        with open(self.config_file()) as f:
            return f.read()

    def pool(self):
        return int(self.config().split("host-pool-mib: ")[1].split()[0])

    def settings(self):
        with open(self.path(".config/radiance/settings.json")) as f:
            return json.load(f)

    def requests(self, path="/v1/chat/completions"):
        try:
            with open(self.dir + "/requests.log") as f:
                return [json.loads(l.split(" ", 1)[1] or "{}") if l.split(" ", 1)[1].strip() else {}
                        for l in f if l.startswith(path)]
        except FileNotFoundError:
            return []


class Server(Case):
    def test_life_cycle(self):
        self.assertIn("API", self.cli("start"))
        self.assertIn("already running", self.cli("start"))
        self.assertIn("running", self.cli("status"))
        self.assertIn("stopped", self.cli("stop"))
        self.assertIn("stopped", self.cli("status", code=3))
        self.assertIn("not running", self.cli("stop"))

    def test_start_and_status_say_what_you_have(self):
        self.cli("config", "set", "temp=0.7")
        out = self.cli("start")
        for part in ("starting qwen4-35b-test.rad (", "context 128K, pictures yes, drafter DFlash2, your changes: temp=0.7", "ready in",
                     "VRAM       14.2 of 16.0 GiB used, 6.0 GiB of it experts (38% of them", "16.2 GiB available", "radiance chat"):
            self.assertIn(part, out)
        self.assertNotIn("\033", out)                            # nothing for terminals when it is piped
        out = self.cli("status")
        for part in ("running for 2 h 5 min, answering 1", "1 changed", "answered   12", "98 tok/s writing on average, 61% of drafts"):
            self.assertIn(part, out)
        self.assertNotIn("settings changed since", out)
        self.cli("config", "set", "temp=0.6")
        self.assertIn("settings changed since it started", self.cli("status"))
        self.assertIn("settings changed since it started", self.cli("start"))
        self.cli("restart")
        self.assertNotIn("settings changed since", self.cli("status"))
        self.assertIn("freed 12.0 GiB of VRAM and 15.0 GiB of RAM", self.cli("stop"))

    def box(self, **new):
        """Change what Docker says about the container."""
        with open(self.dir + "/box.json") as f:
            b = json.load(f)
        with open(self.dir + "/box.json", "w") as f:
            json.dump(dict(b, **new), f)
        return b

    def test_status_tells_a_crash_from_a_stop(self):
        self.cli("start")
        b = self.box(rc=2)
        self.assertIn("started again, 2 time(s)", self.cli("status"))
        os.kill(b["pid"], signal.SIGKILL)
        time.sleep(.2)
        self.box(rc=0)
        self.assertRegex(self.cli("status", code=3), r"loading for \d+ s")
        self.box(st="exited", code=139)
        self.assertRegex(self.cli("status", code=3), r"crashed \d+ s ago \(exit code 139\)\n.*radiance logs")
        self.box(code=143)
        self.assertRegex(self.cli("status", code=3), r"stopped \d+ s ago\n.*radiance start")

    def test_start_waits_for_a_server_that_is_loading(self):
        self.cli("start")
        os.kill(self.box()["pid"], signal.SIGKILL)               # the container is there, but nothing answers
        time.sleep(.2)
        again = subprocess.Popen(["sh", "-c", 'sleep 2; exec "$@"', "sh", sys.executable, HERE + "/mock_server.py", self.config_file()], env=self.env)
        try:
            out = self.cli("start")
        finally:
            again.kill()
            again.wait()
        self.assertIn("already loading", out)
        self.assertIn("ready in", out)
        self.assertEqual(self.started(), 1)

    def test_start_says_why_a_loading_server_failed(self):
        self.cli("start")
        os.kill(self.box()["pid"], signal.SIGKILL)
        time.sleep(.2)
        self.box(rc=1, log="E --kernels: none fit")
        self.assertIn("reason  kernels: none fit", self.cli("start", code=1))
        self.assertEqual(self.started(), 1)

    def started(self):
        with open(self.dir + "/calls.log") as f:
            return sum(c[:2] == ["run", "-d"] for c in map(json.loads, f))

    def test_a_failed_start_gives_the_reason_first(self):
        out = self.cli("start", code=1, FAKE_POOL="999999")
        self.assertIn("reason  the experts do not fit: raise --host-pool-mib\nfix     close programs", out)
        self.assertIn("last lines of the log:", out)
        r = run_cli.load()
        out = r.explain(r.Problem("it stopped while loading\nI one\nE --kernels: none fit\nE second"))
        self.assertTrue(out.startswith("reason  kernels: none fit\nfix     radiance doctor"), out)
        end = "\nI STARTUP REPORT\nW startup report: slow disk\nE startup stopped: out of memory (the reason is said above)\nE no model started"
        self.assertEqual(r.reason("it stopped while loading\nW other\nW short of 14 GiB" + end), "short of 14 GiB")
        self.assertEqual(r.reason("it stopped while loading\nW short\nE --embedding-placement ram: no room" + end), "embedding-placement ram: no room")
        self.assertEqual(r.explain(r.Problem("another server is using port 8000. Stop it first")), "another server is using port 8000. Stop it first")

    def test_config_is_local_and_has_the_context(self):
        self.cli("start")
        self.assertIn('host: "127.0.0.1"', self.config())
        self.assertIn("max-model-len: 131072", self.config())
        self.assertIn('vision-tower-placement: "vram"', self.config())

    def test_first_setup_finds_a_free_port(self):
        port = int(self.env["FAKE_PORT"])
        with socket.socket() as other:
            other.bind(("127.0.0.1", port))
            other.listen()
            self.assertIn("another program uses port %d" % port, self.cli("config"))
        self.assertNotIn("port: %d\n" % port, self.config())

    def test_retries_with_a_larger_pool(self):
        self.cli("config")
        pool = int(self.config().split("host-pool-mib: ")[1].split()[0])
        self.assertIn("retrying", self.cli("start", FAKE_POOL=str(pool + 1500)))
        self.assertIn("host-pool-mib: %d" % (pool + 2048), self.config())

    def test_old_image_drops_newer_keys(self):
        self.assertIn("left out", self.cli("start", FAKE_MODE="old"))
        self.assertNotIn("vision-cache-mib", self.config())

    def test_upstream_image(self):
        self.assertIn("upstream", self.cli("start", FAKE_MODE="upstream"))
        self.assertIn("kernels: \"libr2d,spechub,libavx,libgeneric\"\n", self.config())

    def test_another_kind_of_card_uses_radiances_own_choice(self):
        self.cli("start", FAKE_MODE="newcard")
        self.assertNotIn("kernels:", self.config())

    def test_image_without_kernels(self):
        self.assertIn("radiance:test does not work on this card (gfx1030)", self.cli("start", code=1, FAKE_MODE="nocard"))

    def test_docker_off(self):
        self.assertIn("Docker is not running", self.cli("start", code=1, FAKE_MODE="down"))

    def test_passthrough(self):
        y = self.path("my.yaml")
        open(y, "w").close()
        self.assertIn('["--config", "%s", "--check"]' % y, self.cli("--config", y, "--check"))
        self.assertIn("no such file", self.cli("--config", "/nope.yaml", code=1))


class Images(Case):
    def test_install_before_setup(self):
        self.env["FAKE_MODE"] = "noimage"
        shutil.rmtree(self.models)
        self.assertIn("stilldeadcode/radiance:latest", self.cli("image", "install"))
        self.assertIn("up to date", self.cli("image", "update"))
        self.assertFalse(os.path.exists(self.path(".config/radiance/settings.json")))
        os.makedirs(self.models)
        self.model("qwen4.rad")
        self.cli("config")
        self.assertEqual(self.settings()["image"], "radiance:2.14.0")

    def test_update_history(self):
        source = "example.org:5000/me/engine:edge"
        self.cli("image", "install", source)
        self.assertIn(source, self.cli("image", "update", FAKE_BUILD="2"))
        self.assertIn("2.14.0-222222222222", self.cli("image"))
        self.cli("image", "install", FAKE_BUILD="3", FAKE_VERSION="3")
        self.cli("image", "use", "2.14.0")
        self.assertIn(source, self.cli("image", "update", FAKE_BUILD="4", FAKE_VERSION="4"))
        out = self.cli("image")
        self.assertNotIn("222222222222", out)
        for tag in ("test", "2.14.0", "3", "4"):
            self.assertIn("radiance:" + tag, out)

    def test_update_configured_engine(self):
        self.cli("image", "install", "host:5000/org/engine")
        self.cli("start")
        before = self.settings()
        out = self.cli("image", "update", FAKE_BUILD="2", FAKE_VERSION="2.15")
        self.assertIn("host:5000/org/engine:latest", out)
        self.assertEqual(self.settings()["image"], "radiance:2.15")
        self.assertEqual(self.settings()["models"], before["models"])
        self.assertIn("running", self.cli("status"))
        self.cli("image", "use", "2.14.0")
        self.assertEqual(self.settings()["image"], "radiance:2.14.0")
        self.assertIn("up to date", self.cli("image", "update"))

    def test_legacy_and_failed_update(self):
        self.cli("start")
        before = self.settings()
        self.assertIn("unknown image source", self.cli("image", "update", code=1))
        self.assertIn("registry.example/engine:nightly", self.cli("image", "update", FAKE_MODE="legacy pullfail", code=1))
        self.assertIn("restoring radiance:test", self.cli("image", "update", FAKE_MODE="legacy badstart", code=1))
        self.assertEqual(self.settings(), before)
        self.assertIn("running", self.cli("status"))
        self.assertNotIn("2.14.0", self.cli("image"))

    def tags(self):
        """The names Docker has beside the ones the fake always shows."""
        with open(self.dir + "/tags.json") as f:
            return sorted(json.load(f))

    def test_an_image_for_other_cards_is_refused(self):
        says = "stilldeadcode/radiance:latest does not work on this card (gfx1030)"
        self.assertIn(says, self.cli("image", "install", code=1, FAKE_MODE="noimage nocard"))      # before the first setup
        self.assertEqual(self.tags(), [])                        # the download is gone again
        self.cli("start")
        before = self.settings()
        out = self.cli("image", "install", code=1, FAKE_MODE="nocard")
        self.assertIn(says, out)
        self.assertNotIn("restarting", out)                      # the running server was left alone
        self.assertEqual((self.settings(), self.tags()), (before, []))
        self.assertIn("running", self.cli("status"))

    def test_the_card_is_checked_without_a_model(self):
        shutil.rmtree(self.models)
        self.assertIn("does not work on this card", self.cli("image", "install", code=1, FAKE_MODE="noimage nocard"))

    def test_no_second_name_stays(self):
        self.cli("config")
        self.assertIn("Downloading", self.cli("image", "install"))         # Docker's own progress is shown
        self.assertEqual(self.tags(), ["radiance:2.14.0"])
        self.cli("image", "update")                              # up to date, and pulled again to know that
        self.assertEqual(self.tags(), ["radiance:2.14.0"])
        self.cli("image", "use", "test")
        self.assertNotIn("stays on disk", self.cli("image", "remove", "2.14.0"))
        self.assertEqual(self.tags(), [])

    def test_a_name_the_user_had_stays_and_is_told(self):
        self.cli("config")
        name = "stilldeadcode/radiance:latest"
        subprocess.run(["docker", "pull", name], env=self.env, check=True, capture_output=True)
        self.cli("image", "install")
        self.assertEqual(self.tags(), ["radiance:2.14.0", name])
        self.cli("image", "use", "test")
        self.assertIn("stays on disk, it is also called " + name, self.cli("image", "remove", "2.14.0"))
        self.assertEqual(self.tags(), [name])

    def test_both_reasons_when_the_old_image_fails_too(self):
        self.cli("start")
        out = self.cli("image", "install", code=1, FAKE_MODE="badstart oldbad")
        self.assertIn("new engine failed", out)
        self.assertIn("old engine failed", out)
        self.assertEqual(self.settings()["image"], "radiance:test")
        self.assertEqual(self.tags(), [])

    def test_an_image_of_something_else_is_refused(self):
        self.assertIn("is not a radiance image", self.cli("image", "install", "postgres:17", code=1, FAKE_MODE="noimage notradiance"))
        self.assertEqual(self.tags(), [])

    def ids(self):
        with open(self.dir + "/tags.json") as f:
            return {name: iid[7] for name, iid in json.load(f).items()}

    def test_a_refused_image_gives_the_user_s_name_back(self):
        self.cli("start")
        subprocess.run(["docker", "pull", "me/eng:edge"], env=self.env, check=True, capture_output=True)
        for mode in ("nocard", "badstart"):
            self.cli("image", "install", "me/eng:edge", code=1, FAKE_BUILD="2", FAKE_MODE=mode)
            self.assertEqual(self.ids(), {"me/eng:edge": "1"})
        with open(self.dir + "/calls.log") as f:
            self.assertIn('["rmi", "sha256:%s"]' % ("2" * 64), f.read())       # the refused one does not stay either

    def test_one_build_under_several_names_is_one_image(self):
        self.cli("start")
        self.cli("image", "install", "me/eng:latest")
        for tag in ("2.14.0", "edge"):
            out = self.cli("image", "install", "me/eng:" + tag)
            self.assertIn("up to date", out)
            self.assertNotIn("restarting", out)
        self.assertEqual(self.tags(), ["radiance:2.14.0"])
        self.assertIn("pulling me/eng:edge", self.cli("image", "update"))      # the last one named is the source

    def test_lost_sources_are_recorded_again(self):
        self.cli("image", "install", FAKE_MODE="noimage")
        self.cli("config", FAKE_MODE="noimage")
        os.remove(self.path(".config/radiance/images.json"))
        self.assertIn("unknown image source", self.cli("image", "update", code=1))
        self.cli("image", "install")
        self.assertEqual(self.tags(), ["radiance:2.14.0"])
        self.assertIn("up to date", self.cli("image", "update"))

    def test_remove_never_suggests_deleting_the_image_in_use(self):
        self.cli("config")
        self.cli("image", "install")
        subprocess.run(["docker", "tag", "sha256:" + "1" * 64, "radiance:mine"], env=self.env, check=True)
        out = self.cli("image", "remove", "mine")
        self.assertIn("it is the one in use", out)
        self.assertNotIn("docker rmi", out)

    def test_use_before_setup_says_so(self):
        self.env["FAKE_MODE"] = "noimage"
        self.cli("image", "install")
        self.assertIn("radiance:2.14.0", self.cli("image", "use", "2.14.0"))

    def test_list(self):
        self.assertNotIn("*", self.cli("image"))                 # before the first setup
        self.cli("config")
        out = self.cli("image", FAKE_MODE="litter newer").splitlines()
        self.assertEqual([l.split()[:2] for l in out[1:]], [["radiance:new", "2026-12-25"], ["*", "radiance:test"], ["*", "radiance:same"],
                                                           ["i2", "2026-12-01"], ["radiance:old", "2026-11-01"]])
        self.assertIn("no local Docker image", self.cli("image", code=1, FAKE_MODE="noimage"))

    def test_a_newer_one_is_said_until_you_chose(self):
        self.cli("config", "set", "temp=0.7")
        self.env["FAKE_MODE"] = "newer"
        self.assertIn("newer image, radiance:new", self.cli("start"))
        self.assertIn("newer image, radiance:new", self.cli("status"))
        self.assertIn("image   radiance:new", self.cli("image", "use"))
        self.assertEqual(self.settings()["image"], "radiance:new")
        self.assertIn("temp: 0.7", self.config())
        self.assertNotIn("newer image", self.cli("status"))      # it runs again, with the new one
        self.cli("image", "use", "test")                         # back on purpose, so no more about it
        self.assertEqual(self.settings()["image"], "radiance:test")
        self.assertNotIn("newer image", self.cli("status"))
        self.cli("use")
        self.assertNotIn("newer image", self.cli("status"))
        self.assertIn("no radiance image called", self.cli("image", "use", "nope", code=1))

    def test_remove(self):
        self.cli("config")
        self.env["FAKE_MODE"] = "litter"
        for name in ("test", "radiance:test", "i1"):
            self.assertIn("in use, nothing was removed", self.cli("image", "remove", "old", name, code=1))
        with open(self.dir + "/calls.log") as f:
            self.assertNotIn('["rmi"', f.read())
        self.assertIn("removed radiance:old", self.cli("image", "remove", "old"))
        self.assertIn("image is being used", self.cli("image", "remove", "i2", code=1))


class Models(Case):
    def test_use_part_of_a_name(self):
        self.cli("start")
        self.model("swift-qwen4.rad")
        self.cli("use", "swift")
        self.assertIn("/models/swift-qwen4.rad", self.config())
        self.assertIn("* swift-qwen4.rad", self.cli("list"))

    def test_other_model_is_refused_and_server_kept(self):
        self.cli("start")
        self.model("other.rad")
        self.assertIn("not Qwen4", self.cli("use", "other", code=1))
        self.cli("status")
        self.assertIn("qwen4-35b-test.rad", self.config())

    def test_a_check_that_breaks_off_changes_nothing(self):
        self.cli("start")
        self.model("swift-qwen4.rad")
        before = self.config(), self.settings()
        self.assertIn("Docker is not running", self.cli("use", "swift", code=1, FAKE_MODE="nocheck"))
        self.assertEqual((self.config(), self.settings()), before)
        self.assertEqual(sorted(os.listdir(self.path(".config/radiance"))), [os.path.basename(self.config_file()), "settings.json"])

    def folder(self, name):
        """The state folder of a model."""
        return next(self.path(".local/state/radiance/") + d for d in os.listdir(self.path(".local/state/radiance")) if d.startswith(name))

    def test_each_model_keeps_its_own_settings(self):
        self.cli("config", "set", "temp=0.7")
        self.model("swift-qwen4.rad")
        with open(self.folder("qwen4-35b-test") + "/expert-stats.json", "w") as f:
            f.write("{}")
        self.cli("learn")
        self.assertIn("expert-profile", self.config())
        self.assertIn("nothing yet for this model", self.cli("use", "swift"))
        self.assertIn("temp: 1.0", self.config())
        self.assertNotIn("expert-profile", self.config())
        self.assertIn("/state/swift-qwen4-", self.config())
        self.cli("config", "set", "temp=0.3")
        self.assertIn("changed temp=0.7", self.cli("use", "35b-test"))
        self.assertIn("temp: 0.7", self.config())
        self.assertIn("expert-profile", self.config())
        self.cli("use", "other", code=1)                         # a refused switch loses nothing
        self.assertEqual(len(self.settings()["models"]), 2)
        self.cli("use", "swift")
        self.assertIn("temp: 0.3", self.config())

    def test_use_as_the_very_first_command(self):
        self.assertIn("config", self.cli("use", "35b-test"))      # the folders must exist before Docker sees them

    def test_a_model_that_is_gone_is_named(self):
        self.cli("config")
        os.remove(self.models + "/qwen4-35b-test.rad")
        self.assertIn("the model file is gone", self.cli("start", code=1))

    def test_damaged_settings_are_explained(self):
        self.cli("config")
        path = self.path(".config/radiance/settings.json")
        with open(path) as f:
            s = json.load(f)
        del s["info"]
        with open(path, "w") as f:
            json.dump(s, f)
        self.assertIn("is damaged", self.cli("status", code=1))

    def test_every_quant_has_a_config_file_of_its_own(self):
        self.cli("config", "set", "temp=0.7")
        first = self.config_file()
        with open(first) as f:
            text = f.read()
        self.model("qwen4-35b-test-iq3.rad")
        self.cli("use", "iq3")
        self.assertNotEqual(self.config_file(), first)
        self.cli("config", "set", "temp=0.3", "gpu-headroom-mib=2048")
        with open(first) as f:
            self.assertEqual(f.read(), text)                     # switching and changing left it alone
        with open(first, "w") as f:                              # and it can be changed while another one is active
            f.write(text.replace("top-k: 20", "top-k: 10"))
        self.assertIn("kept your changes", self.cli("use", "qwen4-35b-test"))
        self.assertIn("temp: 0.7\n", self.config())
        self.assertIn("top-k: 10\n", self.config())
        self.assertIn("gpu-headroom-mib: 1024\n", self.config())
        self.cli("start")
        self.cli("use", "iq3")
        self.assertIn("temp: 0.3\n", self.config())
        self.assertIn("gpu-headroom-mib: 2048\n", self.config())

    def test_settings_survive_losing_settings_json(self):
        self.cli("config", "set", "temp=0.7", "gpu-headroom-mib=2048")
        before = self.config()
        os.remove(self.path(".config/radiance/settings.json"))
        self.assertIn("kept your changes", self.cli("config"))
        self.assertEqual(self.config(), before)
        self.assertEqual(self.settings()["models"][self.settings()["active"]], {"models": {"temp": 0.7}, "memory": {"gpu-headroom-mib": 2048}})

    def test_updating_from_1_6(self):
        self.cli("config", "set", "temp=0.7")
        old = self.config().replace("gpu-headroom-mib: 1024", "gpu-headroom-mib: 512")
        s = dict(self.settings(), written=old, headroom=512)
        os.remove(self.config_file())
        with open(self.path(".config/radiance/config.yaml"), "w") as f:
            f.write(old.replace("top-k: 20", "top-k: 10"))
        with open(self.path(".config/radiance/settings.json"), "w") as f:
            json.dump(s, f)
        self.cli("config")
        for l in ("temp: 0.7\n", "top-k: 10\n", "gpu-headroom-mib: 1024\n"):
            self.assertIn(l, self.config())
        self.assertEqual(sorted(os.listdir(self.path(".config/radiance"))), [os.path.basename(self.config_file()), "settings.json"])

    def test_same_file_name_in_two_folders(self):
        for d in "ab":
            os.makedirs(self.models + "/" + d)
            self.model(d + "/twin-qwen4.rad")
        self.cli("use", self.models + "/a/twin-qwen4.rad")
        self.cli("config", "set", "temp=0.7")
        self.cli("use", self.models + "/b/twin-qwen4.rad")
        self.assertIn("temp: 1.0", self.config())

    def test_a_moved_model_keeps_its_settings(self):
        self.cli("config", "set", "temp=0.7")
        old = self.folder("qwen4-35b-test")
        with open(old + "/expert-stats.json", "w") as f:
            f.write("{}")
        os.makedirs(self.models + "/new")
        os.rename(self.models + "/qwen4-35b-test.rad", self.models + "/new/qwen4-35b-test.rad")
        self.cli("use", "35b-test")
        self.assertIn("temp: 0.7", self.config())
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(self.folder("qwen4-35b-test") + "/expert-stats.json"))
        self.assertEqual(list(self.settings()["models"]), [self.settings()["active"]])

    def test_show_follows_the_settings(self):
        self.assertIn("read from the SSD", self.cli("show"))
        self.cli("config", "set", "ngram-placement=ram")
        self.assertRegex(self.cli("show"), r"n-gram table .* in RAM")
        self.model("swift-qwen4.rad")
        self.assertIn("read from the SSD", self.cli("show", "swift"))

    def test_no_model_says_where_to_get_one(self):
        os.remove(self.models + "/qwen4-35b-test.rad")
        for command in ("start", "list"):
            self.assertIn("https://huggingface.co/", self.cli(command, code=1))

    def test_ambiguous_name(self):
        self.model("qwen4-two.rad")
        self.assertIn("which model?", self.cli("use", "qwen4", code=1))


class Settings(Case):
    def test_set_unset_reset(self):
        self.cli("config", "set", "kv-cache-dtype=i6r", "temp=0.7")
        self.assertIn('kv-cache-dtype: "i6r"', self.config())
        self.cli("config", "unset", "temp")
        self.assertIn("temp: 1.0", self.config())
        self.cli("config", "reset")
        self.assertIn('kv-cache-dtype: "i8"', self.config())

    def test_bad_value_changes_nothing(self):
        self.cli("config")
        before = self.config()
        self.assertIn("refused, nothing changed", self.cli("config", "set", "kv-cache-dtype=banana", code=1))
        self.assertEqual(self.config(), before)

    def by_hand(self, a, b):
        with open(self.config_file()) as f:
            text = f.read()
        self.assertIn(a, text)
        with open(self.config_file(), "w") as f:
            f.write(text.replace(a, b))

    def test_changes_made_in_the_file_itself_are_kept(self):
        self.cli("start")
        self.by_hand("gpu-headroom-mib: 1024", "gpu-headroom-mib: 2048   # mine")
        self.by_hand("temp: 1.0", "temp: 0.7")
        self.assertIn(".yaml: gpu-headroom-mib, temp", self.cli("restart"))
        self.assertNotIn("kept", self.cli("restart"))
        self.cli("config", "set", "top-k=10")
        self.cli("use")
        for l in ("gpu-headroom-mib: 2048\n", "temp: 0.7\n", "top-k: 10\n"):
            self.assertIn(l, self.config())

    def test_a_bad_change_in_the_file_stays_there_to_be_corrected(self):
        self.cli("config")
        good = self.config()
        for a, b, why, mode in (('"i8"', '"banana"', "unknown value banana", ""), ("    temp:", "  temp:", "check the spaces", ""),
                                ("127.0.0.1", "0.0.0.0", "only this computer", ""), ("temp: 1.0", "temp: 0.7", "Docker is not running", "down")):
            self.by_hand(a, b)
            edited = self.config()
            self.assertIn(why, self.cli("status", code=1, FAKE_MODE=mode))
            self.assertEqual(self.config(), edited)
            os.remove(self.config_file())
            self.cli("config")
            self.assertEqual(self.config(), good)

    def test_settings_that_cannot_be_read(self):
        self.cli("config")
        for text in ('{"model": "old.rad"}', "{"):
            with open(self.path(".config/radiance/settings.json"), "w") as f:
                f.write(text)
            self.assertIn("Delete it to set up again", self.cli("config", code=1))
        os.remove(self.path(".config/radiance/settings.json"))
        self.assertIn("first run", self.cli("config"))

    def test_the_model_is_not_a_setting(self):
        self.cli("config")
        before = self.config()
        self.assertIn("radiance use", self.cli("config", "set", "model=/models/zzz.rad", code=1))
        self.assertEqual(self.config(), before)

    def test_a_context_size_that_is_no_number(self):
        for v in ("128k", "null", "-1"):
            self.assertIn("whole number", self.cli("config", "set", "max-model-len=" + v, code=1))

    def test_a_chosen_pool_stays(self):
        self.cli("config", "set", "host-pool-mib=9999")
        self.cli("use")
        self.assertEqual(self.pool(), 9999)
        self.assertIn("You chose host-pool-mib", self.cli("start", code=1, FAKE_POOL="12000"))
        self.assertEqual(self.pool(), 9999)

    def test_a_retried_pool_follows_the_context(self):
        self.cli("config")
        first = self.pool()
        self.cli("start", FAKE_POOL=str(first + 500))
        self.assertEqual(self.pool(), first + 1024)
        self.cli("config", "set", "max-model-len=32768")
        self.assertLess(self.pool(), first + 1024)

    def test_set_reaches_every_section(self):
        self.cli("config", "set", "gpu-headroom-mib=2048", "port=8123", "load-timeout=600s", "temp=0.7")
        for l in ("gpu-headroom-mib: 2048\n", "port: 8123\n", 'load-timeout: "600s"\n', "temp: 0.7\n"):
            self.assertIn(l, self.config())
        self.cli("config", "unset", "gpu-headroom-mib")
        self.assertIn("gpu-headroom-mib: 1024\n", self.config())
        self.assertIn("not changed", self.cli("config", "unset", "gpu-headroom-mib", code=1))
        self.assertIn("only this computer", self.cli("config", "set", "host=0.0.0.0", code=1))

    def test_docker_off_changes_nothing(self):
        self.cli("config")
        before = self.config()
        self.cli("config", "set", "temp=0.7", code=1, FAKE_MODE="down")
        self.assertEqual(self.config(), before)


    def test_says_what_changed(self):
        self.assertIn("nothing changed, all defaults", self.cli("config"))
        out = self.cli("config", "set", "temp=0.7", "max-model-len=32768")
        self.assertIn("temp: 1.0 -> 0.7\n", out)
        self.assertIn("max-model-len: 131072 -> 32768\n", out)
        self.assertRegex(out, r"host-pool-mib: \d+ -> \d+")      # follows from the context
        self.assertIn("no setting got another value", self.cli("config", "set", "temp=0.7"))
        self.assertIn("# changed: temp, the default is 1.0\n", self.cli("config"))
        self.assertRegex(self.cli("list"), r"\* qwen4-35b-test.rad .* 2 changed ")
        self.assertIn("temp: 0.7 -> 1.0", self.cli("config", "unset", "temp"))
        self.cli("config", "set", "max-model-len=131072")         # the default itself is not a change
        self.assertIn("nothing changed, all defaults", self.cli("config"))
        self.assertRegex(self.cli("list"), r"\* qwen4-35b-test.rad .* default ")
        self.model("swift-qwen4.rad")
        self.assertIn("switched from qwen4-35b-test.rad to swift-qwen4.rad", self.cli("use", "swift"))


class Edit(Case):
    def edit(self, *seds, keys=b"\x04", code=0, args=()):
        """Run `radiance edit` with an editor that applies the next sed script each time it opens."""
        with open(self.dir + "/editor", "w") as f:
            f.write('#!/bin/sh\necho >> "$FAKE_DIR/opened"\ncase $(wc -l < "$FAKE_DIR/opened") in\n' +
                    "".join("%d) sed -i '%s' \"$1\";;\n" % x for x in enumerate(seds, 1)) + "esac\n")
        if os.path.exists(self.dir + "/opened"):
            os.remove(self.dir + "/opened")
        ours, theirs = pty.openpty()
        os.write(ours, keys)
        try:
            r = subprocess.run(["radiance", "edit", *args], env=dict(self.env, VISUAL="", EDITOR="sh %s/editor" % self.dir),
                               stdin=theirs, text=True, capture_output=True, timeout=120)
        finally:
            os.close(ours)
            os.close(theirs)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def test_changes_are_kept_by_later_saves(self):
        self.assertIn("saved", self.edit("s/temp: 1.0/temp: 0.7  # mine/;s/host-headroom-mib: 4096/host-headroom-mib: 2048/;s/port: .*/port: 8123/"))
        self.cli("config", "set", "top-k=10")
        for l in ("temp: 0.7\n", "host-headroom-mib: 2048\n", "port: 8123\n", "top-k: 10\n"):
            self.assertIn(l, self.config())
        self.cli("use")
        self.assertIn("host-headroom-mib: 2048\n", self.config())
        self.edit("/temp:/d;/host-headroom-mib/d")
        self.assertIn("temp: 1.0\n", self.config())
        self.assertIn("host-headroom-mib: 4096\n", self.config())

    def test_no_change(self):
        self.cli("config")
        before = self.config()
        self.assertIn("nothing changed", self.edit("s/zzz//"))
        self.assertEqual(self.config(), before)

    def test_refused_edit_changes_nothing(self):
        self.cli("config")
        before = self.config()
        for sed, why in (("s/\"i8\"/banana/", "unknown value banana"), ("s/127.0.0.1/0.0.0.0/", "only this computer"),
                         ("s/port: .*/port: x/", "port must be"), ("s/    model: .*/    model: x/", "radiance use"),
                         ("s/    temp:/  temp:/", "check the spaces"), ("s/temp: 1.0/temp/", "KEY: VALUE"),
                         ("s/temp: 1.0/temp: [1]/", "plain values")):
            self.assertIn(why, self.edit(sed, code=1))
            self.assertEqual(self.config(), before)

    def test_opens_the_file_of_the_model_in_use(self):
        self.cli("config")
        out = self.edit('s/temp: 1.0/temp: 0.7/;w \'"$FAKE_DIR"\'/seen')
        self.assertIn("changed for qwen4-35b-test.rad: temp", out)
        self.assertIn("# The settings of qwen4-35b-test.rad", self.config())
        self.assertEqual([d for d in os.listdir(tempfile.gettempdir()) if d.startswith("radiance-") and not d.startswith("radiance-test-")
                          and os.path.getmtime(tempfile.gettempdir() + "/" + d) > os.path.getmtime(self.dir + "/opened")], [])

    def test_a_window_closed_after_saving_loses_nothing(self):
        self.cli("config")
        self.edit("s/temp: 1.0/temp: 0.7/;w /dev/null\n' \"$1\"; kill -9 $PPID; true '", code=-9)
        self.assertIn("kept your changes", self.cli("config"))
        self.assertIn("temp: 0.7", self.config())

    def test_refused_edit_can_be_corrected(self):
        out = self.edit("s/\"i8\"/banana/", "s/banana/i6r/", keys=b"\n")
        self.assertIn("refused", out)
        self.assertIn('kv-cache-dtype: "i6r"', self.config())

    def test_defaults_are_for_every_model(self):
        self.cli("config", "set", "top-k=10")
        out = self.edit("s/temp: 1.0/temp: 0.7/;s/top-k: 20/top-k: 30/;s/gpu-headroom-mib: 1024/gpu-headroom-mib: 2048/", args=["--default"])
        self.assertIn("temp: 1.0 -> 0.7\n", out)
        self.assertIn("top-k: 20 -> 30  (qwen4-35b-test.rad keeps its own value)", out)
        for l in ("temp: 0.7\n", "top-k: 10\n", "gpu-headroom-mib: 2048\n"):
            self.assertIn(l, self.config())
        self.assertNotIn("changed: temp", self.cli("config"))
        self.model("swift-qwen4.rad")
        self.assertIn("nothing yet for this model", self.cli("use", "swift"))
        for l in ("temp: 0.7\n", "top-k: 30\n", "gpu-headroom-mib: 2048\n"):
            self.assertIn(l, self.config())
        self.cli("config", "set", "temp=0.3")
        self.assertIn("temp: 0.3 -> 0.7", self.cli("config", "unset", "temp"))
        self.edit("/temp:/d;/gpu-headroom/d", args=["--default"])          # built-in again
        self.assertIn("temp: 1.0\n", self.config())
        self.assertEqual(self.settings()["defaults"], {"models": {"top-k": 30}})
        self.assertNotIn("kept your changes", self.cli("use", "35b-test"))  # its file was not edited by hand
        for l in ("temp: 1.0\n", "top-k: 10\n", "gpu-headroom-mib: 1024\n"):
            self.assertIn(l, self.config())

    def test_defaults_left_out_or_new(self):
        self.edit("s/prefix-cache-mib: .*/prefix-cache-mib: null/;s/temp: 1.0/&\\n    min-p: 0.1/", args=["--default"])
        self.assertNotIn("prefix-cache-mib", self.config())
        self.assertIn("min-p: 0.1\n", self.config())
        self.assertIn("nothing changed", self.edit("s/zzz//", args=["--default"]))
        self.edit("/prefix-cache-mib/d;/min-p/d", args=["--default"])
        self.assertIn("prefix-cache-mib: 1536\n", self.config())
        self.assertNotIn("min-p", self.config())

    def test_refused_defaults_change_nothing(self):
        self.cli("config")
        before = self.config(), self.settings()
        for sed, why in (("s/\"i8\"/banana/", "unknown value banana"), ("s/max-model-len: .*/max-model-len: x/", "whole number"),
                         ("s/temp: 1.0/temp/", "KEY: VALUE"), ("s/temp: 1.0/host-pool-mib: 9000/", "for each model"),
                         ("s/temp: 1.0/model: x/", "radiance use")):
            self.assertIn(why, self.edit(sed, code=1, args=["--default"]))
            self.assertEqual((self.config(), self.settings()), before)

    def test_needs_a_terminal(self):
        r = subprocess.run(["radiance", "edit"], env=self.env, stdin=subprocess.DEVNULL, text=True, capture_output=True)
        self.assertEqual(r.returncode, 2)


class Speed(Case):
    def test_bench(self):
        self.assertIn("not running", self.cli("bench", code=1))
        self.cli("start")
        with open(self.dir + "/box.json") as f:
            os.kill(json.load(f)["pid"], signal.SIGKILL)
        time.sleep(.2)
        self.assertIn("still loading", self.cli("bench", code=1))
        self.cli("restart")
        self.assertIn("this server: writing 100.0 tok/s, reading 2000 tok/s, 60% of drafts accepted", self.cli("bench"))

    def test_bench_runs(self):
        self.assertIn("1 or more", self.cli("bench", "--runs", "0", code=2))
        self.cli("start")
        self.cli("bench")
        one = len(self.requests())
        out = self.cli("bench", "-r", "2")
        self.assertEqual(len(self.requests()), 3 * one)
        speed = ": writing 100.0 tok/s, reading 2000 tok/s, 60% of drafts accepted\n"
        self.assertIn("this server, run 1" + speed + "this server, run 2" + speed + "average" + speed, out)

    def test_a_setting_can_be_left_out(self):
        self.cli("config", "set", "prefix-cache-mib=null")
        self.assertIn("reserved by the server", self.cli("start"))

    def test_learn_and_undo(self):
        self.cli("start")
        state = self.path(".local/state/radiance/")
        state += os.listdir(state)[0]
        self.assertIn("no expert statistics", self.cli("learn", code=1))
        self.cli("status")                                       # the server is back
        with open(state + "/expert-stats.json", "w") as f:
            f.write('{"uptime_s": 11')
        self.assertIn("are damaged", self.cli("learn", code=1))
        self.cli("status")
        self.assertIn("nothing was learned", self.cli("learn", "--undo"))
        with open(state + "/expert-stats.json", "w") as f:
            json.dump({"uptime_s": 1159.4, "tokens": {"prefill": 4000, "decode": 1200, "mixed": 0, "draft": 9999}}, f)
        out = self.cli("learn")
        self.assertIn("last run: 19 min, 5,200 tokens", out)
        self.assertIn("that is little", out)
        self.assertIn("expert-profile", self.config())
        self.cli("clean", "--yes")
        self.assertEqual(len(os.listdir(state)), 2)              # in use, so not a leftover
        self.assertIn("forgot", self.cli("learn", "-u"))
        self.assertEqual(os.listdir(state), [])
        self.cli("status")
        self.assertNotIn("expert-profile", self.config())


class Terminal(Case):
    def tty(self, *args, keys, code=0, **env):
        """Run a command that asks something, with `keys` typed ahead."""
        ours, theirs = pty.openpty()
        os.write(ours, keys)
        try:
            r = subprocess.run(["radiance", *args], env=dict(self.env, **env), stdin=theirs, text=True, capture_output=True, timeout=60)
        finally:
            os.close(ours)
            os.close(theirs)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout + r.stderr


class Clean(Terminal):
    def litter(self):
        """One of everything that can build up. Returns what must go and what must stay."""
        self.cli("config")
        self.model("gone-qwen4.rad")
        self.cli("use", "gone")
        self.cli("use", "35b-test")
        os.remove(self.models + "/gone-qwen4.rad")
        state, tmp = self.path(".local/state/radiance/"), self.dir + "/tmp/"
        gone = [state + next(d for d in os.listdir(state) if d.startswith("gone"))]
        stay = [state + next(d for d in os.listdir(state) if d.startswith("qwen4"))]
        for name in ("radiance-aaaaaaaa", "radiance-bbbbbbbb", "radiance-cccccccc", "radiance-something"):
            os.makedirs(tmp + name)
            open(tmp + name + ("/notes.txt" if "bbb" in name else "/config.yaml"), "w").close()
            if "ccc" not in name:
                os.utime(tmp + name, (1, 1))
            (gone if "aaa" in name else stay).append(tmp + name)
        for f in (state + "expert-profile.json.old", stay[0] + "/tune.json", self.path(".config/radiance/settings.json.tmp")):
            open(f, "w").close()
            gone.append(f)
        self.env.update(TMPDIR=self.dir + "/tmp", FAKE_MODE="litter")
        return gone, stay

    def removed(self):
        with open(self.dir + "/calls.log") as f:
            return [c[1] for c in map(json.loads, f) if c[0] in ("rm", "rmi") and c[1] != "-f"]

    def test_yes_deletes_only_leftovers(self):
        gone, stay = self.litter()
        self.assertIn("leftover(s) of this tool", subprocess.run(["radiance", "doctor"], env=self.env, text=True, capture_output=True).stdout)
        self.assertIn("2 Docker image(s) not in use", self.cli("clean", "--yes"))
        self.assertEqual([p for p in gone if os.path.exists(p)], [])
        self.assertEqual([p for p in stay if not os.path.exists(p)], [])
        self.assertEqual(self.removed(), ["c0"])                 # never an image
        self.assertNotIn("gone", self.config() + self.cli("clean"))
        self.assertEqual(self.requests(), [])

    def test_yes_keeps_settings_of_a_drive_that_is_away(self):
        drive = self.dir + "/drive"
        os.makedirs(drive)
        with open(drive + "/usb-qwen4.rad", "wb") as f:
            f.write(b"\0" * 1024)
        self.cli("use", drive + "/usb-qwen4.rad")
        self.cli("config", "set", "temp=0.3")
        self.cli("use", "35b-test")
        os.rename(drive, drive + "-away")
        self.assertIn("kept", self.cli("clean", "--yes"))
        os.rename(drive + "-away", drive)
        self.cli("use", drive + "/usb-qwen4.rad")
        self.assertIn("temp: 0.3", self.config())

    def test_asks_about_each(self):
        gone, stay = self.litter()
        self.tty("clean", keys=b"n\ny\n" + b"n\n" * 20)
        self.assertEqual([os.path.exists(p) for p in gone], [True, True, False, True, True])
        self.assertEqual(self.removed(), [])

    def test_nothing_to_clear(self):
        self.cli("config")
        self.env["TMPDIR"] = self.dir
        self.assertNotIn("settings", self.cli("clean"))


class Connect(Case):
    def test_prints_every_app_and_writes_nothing(self):
        self.cli("config", "set", "max-model-len=65536")
        files = lambda: sorted((p, os.path.getmtime(p)) for d, _, fs in os.walk(self.home) for p in (d + "/" + f for f in fs))
        before, url = files(), "http://127.0.0.1:" + self.env["FAKE_PORT"]
        apps = [l.split()[0] for l in self.cli("connect").split("\n\n")[0].splitlines()]
        self.assertEqual(len(apps), 8)
        for app in apps:
            out = self.cli("connect", app)
            for part in (url, "qwen4", "65536"):
                self.assertIn(part, out, app)
            self.assertEqual(url + "/v1" in out, app != "claude-code")
            for block in out.split("Paste into ")[1:]:
                where, text = block.split(":\n\n", 1)
                if where.endswith(".json"):
                    json.JSONDecoder().raw_decode(text)
                elif where.endswith(".toml"):
                    try:
                        import tomllib
                    except ImportError:                            # before Python 3.11
                        continue
                    d = tomllib.loads(text.split("\nIf the file")[0])
                    self.assertEqual(d["model_providers"][d["model_provider"]]["wire_api"], "responses")
        self.assertEqual(files(), before)


class Asking(Case):
    def files(self):
        return {p: os.path.getsize(p) for d, _, fs in os.walk(self.home) for p in (d + "/" + f for f in fs)}

    def test_run_sends_one_message_and_keeps_nothing(self):
        self.cli("start")
        before = self.files()
        self.assertIn("Paris.", self.cli("run", "Capital", "of", "France?"))
        self.assertEqual(self.requests()[0]["messages"], [{"role": "user", "content": "Capital of France?"}])
        self.assertEqual(len(self.requests("/reset_prefix_cache")), 1)
        self.assertEqual(self.files(), before)

    def test_run_with_picture_and_without_thinking(self):
        self.cli("start")
        with open(self.path("a.png"), "wb") as f:
            f.write(PNG)
        self.cli("run", "What?", "--image", self.path("a.png"), "--no-think")
        r = self.requests()[0]
        self.assertEqual(r["messages"][0]["content"][0]["type"], "image_url")
        self.assertFalse(r["chat_template_kwargs"]["enable_thinking"])

    def pipe(self, data, code=0):
        r = subprocess.run(["radiance", "run", "Explain", "this"], env=self.env, input=data, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stderr.decode()

    def test_run_takes_piped_text(self):
        self.cli("start")
        before = self.files()
        self.pipe("+ caf\u00e9\n".encode())
        said = self.requests()[-1]["messages"][0]["content"]
        self.assertIn("+ caf\u00e9", said[0]["text"])
        self.assertEqual(said[1]["text"], "Explain this")
        self.assertIn("nothing came through", self.pipe(b""))
        self.assertEqual(self.requests()[-1]["messages"][0]["content"], "Explain this")
        self.assertIn("only text", self.pipe(PNG, code=1))
        self.assertIn("too long", self.pipe(b"a" * 3000000, code=1))
        self.assertEqual(len(self.requests()), 2)
        self.assertEqual(self.files(), before)

    def test_control_codes_are_not_printed(self):
        self.cli("start")
        self.assertIn("a[2J1mb]52;c;eA==\n\tcaf\u00e9\n", self.cli("run", "CODES"))
        out = self.chat([(b"CODES\n", b"\n>>> "), (b"two\n", b"\n>>> "), (b"\x04", b"")])
        self.assertIn(b"\r\n\r\na[2J1mb]52;c;eA==\r\n\tcaf\xc3\xa9\r\n", out)
        said = self.requests()[-1]["messages"][1]                # the server gets its own words back, unchanged
        self.assertIn("\x1b[2J", said["content"])
        self.assertIn("\x1b", said["reasoning_content"])

    def test_an_answer_that_breaks_off_is_said(self):
        self.cli("start")
        self.assertIn("the answer broke off", self.cli("run", "BREAK", code=1))
        out = self.chat([(b"BREAK\n", b"\n>>> "), (b"two\n", b"\n>>> "), (b"\x04", b"")])
        self.assertIn(b"the answer broke off", out)
        self.assertEqual(len(self.requests()[-1]["messages"]), 1)         # the chat goes on without that message

    def test_server_refusal_is_shown(self):
        self.cli("start")
        self.assertIn("image too large", self.cli("run", "REFUSE", code=1))

    def chat(self, keys, kill=None, first=b">>> "):
        pid, fd = pty.fork()
        if pid == 0:
            os.execvpe("radiance", ["radiance", "chat"], self.env)
        out = b""

        def wait_for(what, start, limit=20):
            nonlocal out
            end = time.time() + limit
            while what not in out[start:]:
                if time.time() > end:
                    self.fail("no %r in %r" % (what, out[start:]))
                if select.select([fd], [], [], .1)[0]:
                    try:
                        out += os.read(fd, 9999)
                    except OSError:
                        break
        wait_for(first, 0)
        wait_for(b">>> ", 0)
        for k, answer in keys:
            at = len(out)
            os.write(fd, k)
            wait_for(answer, at)
        if kill:
            os.kill(pid, kill)
        wait_for(b"chat deleted", 0)
        os.waitpid(pid, 0)
        os.close(fd)
        return out

    def test_chat_remembers_then_deletes(self):
        self.cli("start")
        before = self.files()
        self.chat([(b"one\n", b"\n>>> "), (b"two\n", b"\n>>> "), (b"/clear\n", b"\n>>> "), (b"three\n", b"\n>>> "), (b"\x04", b"")])
        self.assertEqual([len(r["messages"]) for r in self.requests()], [1, 3, 1])
        self.assertEqual(len(self.requests("/reset_prefix_cache")), 2)
        self.assertEqual(self.files(), before)

    def test_chat_paste_picture(self):
        self.cli("start")
        import readline
        if "libedit" in (readline.__doc__ or ""):
            self.chat([(b"\x04", b"")], first=b"cannot paste")
            self.skipTest("this Python has no GNU readline; the message about it was checked instead")
        with open(self.dir + "/clip.png", "wb") as f:
            f.write(PNG)
        self.chat([(b"what is \x16", b"[picture 1]"), (b"\n", b"\n>>> "), (b"\x04", b"")])
        kinds = [p["type"] for p in self.requests()[0]["messages"][0]["content"]]
        self.assertEqual(kinds, ["text", "image_url", "text"])

    def test_closing_the_window_deletes_the_chat(self):
        self.cli("start")
        self.chat([(b"one\n", b"\n>>> ")], kill=signal.SIGHUP)
        self.assertEqual(len(self.requests("/reset_prefix_cache")), 1)


class Files(Case):
    def attach(self, name, data):
        with open(self.path(name), "wb") as f:
            f.write(data)
        return run_cli.load().attach(self.path(name))

    def test_text_and_picture(self):
        self.assertIn("x = 1", self.attach("a.py", b"x = 1")[0][0]["text"])
        self.assertIn("caf\u00e9", self.attach("a.txt", b"caf\xe9")[0][0]["text"])
        self.assertEqual(self.attach("a.bin", PNG)[1], "picture")

    def test_docx(self):
        with zipfile.ZipFile(self.path("a.docx"), "w") as z:
            z.writestr("word/document.xml", "<w:p><w:t>Tom &amp; Jo</w:t></w:p><w:p><w:t>two</w:t></w:p>")
        with open(self.path("a.docx"), "rb") as f:
            self.assertIn("Tom & Jo\ntwo", self.attach("b.docx", f.read())[0][0]["text"])

    def test_unreadable(self):
        for name, data in (("a.dat", b"a\0b"), ("empty.txt", b""), ("fake.docx", b"no")):
            with self.assertRaises(RuntimeError):
                self.attach(name, data)


class Doctor(Case):
    def test_ram_speed(self):
        stick = "E: MEMORY_DEVICE_%d_SPEED_MTS=%d\nE: MEMORY_DEVICE_%d_PART_NUMBER=%s\nE: MEMORY_DEVICE_%d_CONFIGURED_SPEED_MTS=%d\n"
        speed = run_cli.load().ram_speed
        both = lambda top, name, now: "".join(stick % (n, top, n, name, n, now) for n in (0, 2)) + "E: MEMORY_DEVICE_1_PRESENT=0\n"
        self.assertEqual(speed(both(3200, "F4-3200C16-16GVK", 3200)), (2, 3200, 3200))
        self.assertEqual(speed(both(2133, "F4-3600C16-16GVK", 2133)), (2, 2133, 3600))
        self.assertEqual(speed(both(3200, "unknown", 2133)), (2, 2133, 3200))
        self.assertEqual(speed(""), (0, 0, 0))

    def test_pcie_links(self):
        d = self.dir
        for name, now, top in (("root", 8, 8), ("up", 8, 16), ("down", 16, 16), ("card", 16, 16)):
            d += "/" + name
            os.makedirs(d)
            for k, v in (("current_link_width", "16"), ("current_link_speed", "%.1f GT/s PCIe" % now), ("max_link_speed", "%.1f GT/s PCIe" % top)):
                with open(d + "/" + k, "w") as f:
                    f.write(v)
        self.assertEqual(run_cli.load().pcie_links(d), [(16, 16, 16), (16, 16, 16), (16, 8, 16), (16, 8, 8)])

    def doctor(self, mode=""):
        return subprocess.run(["radiance", "doctor"], env=dict(self.env, FAKE_MODE=mode), text=True, capture_output=True).stdout

    def test_before_the_first_setup(self):
        self.assertIn("ok    Docker works and has a radiance image", self.doctor())
        os.remove(self.models + "/qwen4-35b-test.rad")
        out = self.doctor("noimage")
        self.assertIn("BAD   no local Docker image called radiance\n        fix: Install one", out)
        self.assertIn("BAD   no Qwen4 .rad file", out)
        self.assertIn("BAD   Docker is not running", self.doctor("down"))
        self.assertFalse(os.path.exists(self.path(".config/radiance")))

    def test_docker_off_after_the_setup(self):
        self.cli("config")
        self.assertRegex(self.doctor("down"), r"BAD   Docker is not running[\s\S]*problem\(s\) to fix")

    def test_says_what_to_do(self):
        os.makedirs(self.dir + "/bin")
        with open(self.dir + "/bin/udevadm", "w") as f:
            f.write("#!/bin/sh\necho MEMORY_DEVICE_0_SPEED_MTS=3200; echo MEMORY_DEVICE_0_CONFIGURED_SPEED_MTS=2133\n")
        os.chmod(self.dir + "/bin/udevadm", 0o755)
        out = subprocess.run(["radiance", "doctor"], env=dict(self.env, PATH=self.dir + "/bin:" + self.env["PATH"]), text=True, capture_output=True).stdout
        for part in ("2133 MT/s but is made for 3200", "XMP", "only one RAM stick", "Above 4G Decoding and Resizable BAR on"):
            self.assertIn(part, out)


class Install(Case):
    def test_update(self):
        self.sh(self.ROOT + "/install.sh")
        target = self.path(".local/bin/radiance")
        self.env["RADIANCE_CLI_URL"] = self.release("broken", "wrong")
        self.assertIn("checksum", self.sh(target, "update", code=1))
        self.check()
        self.env["RADIANCE_CLI_URL"] = self.release("good")
        self.assertIn("up to date", self.sh(target, "update"))
        with open(target) as f:
            old = f.read().replace(run_cli.load().VERSION, "0.0.1")
        with open(target, "w") as f:
            f.write(old)
        self.assertIn("updated", self.sh(target, "update"))
        self.check()

    def test_update_with_a_linked_home(self):
        self.sh(self.ROOT + "/install.sh")
        self.env["RADIANCE_CLI_URL"] = self.release("good")
        os.symlink(self.home, self.dir + "/link")
        self.env["HOME"] = self.dir + "/link"                    # /home is a link on some systems
        target = self.dir + "/link/.local/bin/radiance"
        self.assertIn("up to date", self.sh(target, "update"))
        os.remove(target)
        os.symlink(self.ROOT + "/radiance", target)              # a link to a copy of the project is not an installation
        self.assertIn("run the installed command", self.sh(target, "update", code=1))

    ROOT = os.path.dirname(HERE)

    def sh(self, *cmd, code=0, **kw):
        r = subprocess.run(cmd, env=self.env, text=True, capture_output=True, timeout=60, **kw)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertEqual([f for f in os.listdir(self.path(".local/bin")) if f != "radiance"], [])      # nothing half done
        return r.stdout + r.stderr

    def check(self):
        with open(self.path(".local/bin/radiance")) as a, open(self.ROOT + "/radiance") as b:
            self.assertEqual(a.read(), b.read())
        self.assertTrue(os.access(self.path(".local/bin/radiance"), os.X_OK))
        with open(self.path(".local/share/bash-completion/completions/radiance")) as f:
            self.assertIn("complete -F _radiance radiance", f.read())

    def piped(self, **kw):
        """Like curl ... | sh, in a folder that has some other file called radiance."""
        with open(self.home + "/radiance", "w") as f:
            f.write("not this one")
        with open(self.ROOT + "/install.sh") as f:
            return self.sh("sh", stdin=f, cwd=self.home, **kw)

    def test_from_the_project_folder_and_again(self):
        self.sh(self.ROOT + "/install.sh")
        self.assertIn("installed", self.sh(self.ROOT + "/install.sh"))
        self.check()

    def release(self, name, sums=None):
        """A folder like a GitHub release. Returns the address of `radiance` in it."""
        d = self.dir + "/" + name
        os.makedirs(d)
        shutil.copy(self.ROOT + "/radiance", d)
        with open(d + "/radiance", "rb") as f:
            good = hashlib.sha256(f.read()).hexdigest() + "  radiance\n"
        with open(d + "/SHA256SUMS", "w") as f:
            f.write("0" * 64 + "  install.sh\n" + (good if sums is None else sums))
        return "file://" + d + "/radiance"

    def test_piped_from_curl(self):
        self.env["RADIANCE_CLI_URL"] = self.release("good")
        self.piped()
        self.check()

    def test_old_python_is_refused(self):
        os.makedirs(self.dir + "/bin")
        os.makedirs(self.path(".local/bin"))
        with open(self.dir + "/bin/python3", "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(self.dir + "/bin/python3", 0o755)
        self.env["PATH"] = self.dir + "/bin:" + self.env["PATH"]
        self.assertIn("Python 3.9 or newer", self.sh(self.ROOT + "/install.sh", code=1))

    def test_failures_change_nothing(self):
        self.sh(self.ROOT + "/install.sh")
        for url in ("file:///nope", self.release("bad", "0" * 64 + "  radiance\n"), self.release("none", "")):
            self.env["RADIANCE_CLI_URL"] = url
            self.piped(code=1)
            self.check()
        with open(self.path(".local/bin/radiance"), "w") as f:
            f.write("the original program")
        self.assertIn("another program", self.sh(self.ROOT + "/install.sh", code=1))
        with open(self.path(".local/bin/radiance")) as f:
            self.assertEqual(f.read(), "the original program")


class CommandLine(Case):
    def test_help_and_typos(self):
        self.assertIn("Usage: radiance", self.cli("--help"))
        self.assertIn("Did you mean 'start'", self.cli("strat", code=2))
        self.assertIn("radiance chat", self.cli("run", code=2))

    def test_every_command_is_explained_everywhere(self):
        with open(os.path.dirname(HERE) + "/README.md") as f:
            readme = f.read()
        commands = run_cli.load().parser()[1]
        self.assertIn("image", commands)
        for c in commands:
            self.assertIn("usage: radiance " + c, self.cli(c, "--help"))
            if c != "completion":                                # only the installer needs it
                self.assertRegex(self.cli("--help"), r"(?m)^  %s\b" % c)
                self.assertRegex(readme, r"(?m)^\|.*`%s\b" % c)

    def test_completion(self):
        r = subprocess.run(["bash", "-c", 'source <(radiance completion); COMP_WORDS=(radiance st); COMP_CWORD=1; '
                            '_radiance; echo "${COMPREPLY[@]}"'], env=self.env, text=True, capture_output=True)
        self.assertEqual(r.stdout.split(), ["start", "stop", "status"])

    def test_every_option_has_a_short_form_and_completion(self):
        def options(p):
            for x in p._actions:
                if isinstance(x, argparse._SubParsersAction):
                    for q in x.choices.values():
                        yield from options(q)
                elif x.option_strings and x.dest != "help" and x.help != argparse.SUPPRESS:
                    yield p.prog.split()[1], x.option_strings
        found = list(options(run_cli.load().parser()[0]))
        self.assertIn(("bench", ["-r", "--runs"]), found)
        for cmd, names in found:
            self.assertTrue(any(len(n) == 2 for n in names), (cmd, names))
            r = subprocess.run(["bash", "-c", 'source <(radiance completion); COMP_WORDS=(radiance %s -); COMP_CWORD=2; '
                                '_radiance; printf "%%s\\n" "${COMPREPLY[@]}"' % cmd], env=self.env, text=True, capture_output=True)
            self.assertLessEqual(set(names), set(r.stdout.split()), cmd)


if __name__ == "__main__":
    unittest.main()
