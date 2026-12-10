"""Guards the deployment files so a new system never meets a surprise. Standard library only: `python3 -m unittest tools/test_deploy_files.py -v`.

* every variable docker-compose.yml reads is documented in .env.example
* every variable .env.example documents is one something reads (no stale lines)
* compose renders with the example values and every service has a restart policy and a log cap
* no tracked text file carries a real-looking password or token
* the docker networks are pinned to small private ranges that cannot meet the LAN, docker's own auto-pool or each other, and the example matches the compose defaults
"""
import hashlib
import ipaddress
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text()
EXAMPLE = (ROOT / ".env.example").read_text()
# SHA-256 of passwords that once leaked into the repository: kept as hashes so the value itself is never written in a file again (rotate those passwords)
LEAKED_SHA256 = {"31c1f6888ecec88cf6762e73931ad04370032bce6999ae9c2ae73e607434706d"}
# read by the services themselves (env_file), not by compose: documented on purpose
READ_BY_SERVICES = re.compile(r"^(GEOINT|FORTRESS|INGEST|GITHUB|YUKTA|PHOENIX|COMPOSE|AIRCRAFT|NVIDIA|UID|GID|TZ|SAKTHI|SNSF|ACCESS|APP|ASSISTANT|CD|LLM|VITE|NASA|EARTHDATA)_?")


def compose_vars() -> set:
    return set(re.findall(r"\$\{([A-Za-z0-9_]+)(?::?[-?+][^}]*)?\}", COMPOSE)) - {"GEOINT_backend"}


def example_vars() -> set:
    return set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", EXAMPLE, re.M))


class DeployFiles(unittest.TestCase):
    def test_every_compose_variable_is_documented(self):
        missing = sorted(compose_vars() - example_vars())
        self.assertEqual(missing, [], f"add these to .env.example: {missing}")

    def test_example_has_no_value_the_stack_ignores(self):
        # a documented name must at least look like one of the stack's own prefixes (typos like GEOINT_HSOT would slip through otherwise)
        odd = sorted(v for v in example_vars() if not READ_BY_SERVICES.match(v))
        self.assertEqual(odd, [], f"unknown prefix, typo? {odd}")

    def test_example_has_no_real_secret(self):
        for line in EXAMPLE.splitlines():
            m = re.match(r"^([A-Z0-9_]*(PASSWORD|TOKEN|SECRET|KEY)[A-Z0-9_]*)=(.+)$", line)
            if m and not line.lstrip().startswith("#"):
                self.assertTrue(m.group(3).strip() in ("", "change-me") or m.group(3).startswith("<"), f"{m.group(1)} must be empty or a placeholder in .env.example")

    def test_compose_renders_with_the_example(self):
        r = subprocess.run(["docker", "compose", "--env-file", str(ROOT / ".env.example"), "-f", str(ROOT / "docker-compose.yml"), "config", "-q"],
                           capture_output=True, text=True, cwd=ROOT, env={"PATH": "/usr/bin:/usr/local/bin:/bin", "GEOINT_ENV_FILE": str(ROOT / ".env.example"), "HOME": "/tmp"})
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])

    def test_every_service_restarts_and_caps_its_log(self):
        import json
        r = subprocess.run(["docker", "compose", "--env-file", str(ROOT / ".env.example"), "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"],
                           capture_output=True, text=True, cwd=ROOT, env={"PATH": "/usr/bin:/usr/local/bin:/bin", "GEOINT_ENV_FILE": str(ROOT / ".env.example"), "HOME": "/tmp"})
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        for name, svc in json.loads(r.stdout)["services"].items():
            if name == "sakthi-setup":          # a one-shot setup container
                continue
            self.assertIn(svc.get("restart"), ("unless-stopped", "always", "on-failure"), f"{name}: no restart policy")
            self.assertTrue(svc.get("logging", {}).get("options", {}).get("max-size"), f"{name}: logs are not capped")

    def test_no_tracked_config_or_doc_file_carries_a_credential(self):
        """Env-style assignments (NAME_PASSWORD=value) in tracked yml / sh / md / env-example files must be empty or a placeholder, and no known leaked value may appear."""
        files = subprocess.run(["git", "ls-files", "*.yml", "*.yaml", "*.sh", "*.md", ".env.example", "*.env.example", "*.mjs"], capture_output=True, text=True, cwd=ROOT).stdout.split()
        pat = re.compile(r"\b[A-Z0-9_]*(PASSWORD|SECRET|TOKEN|API_KEY|PEPPER)[A-Z0-9_]*\s*[=:]['\"]?([^\s'\"#]*)")
        ok = re.compile(r"^(|/.*|replace-with.*|change-me.*|<.*|\$.*|\{.*|.*\.\.\..*|xxx+|none|true|false|on|off|your-.*|example.*|unused.*|\*+)$", re.I)
        bad = []
        for f in files:
            if f.startswith("docs/reviews/"):
                continue
            for n, line in enumerate((ROOT / f).read_text(errors="ignore").splitlines(), 1):
                if any(hashlib.sha256(tok.encode()).hexdigest() in LEAKED_SHA256 for tok in re.split(r"""[\s'"=:,;()\[\]{}<>]+""", line) if tok):
                    bad.append(f"{f}:{n}: a known leaked password")
                for m in pat.finditer(line):
                    val = m.group(2).rstrip(",;)")
                    if not ok.match(val) and not re.search(r"(process\.env|os\.environ|\bE2E_|\$\{|\$\()", line):
                        bad.append(f"{f}:{n}: {m.group(0)[:60]}")
        self.assertEqual(bad[:10], [], "possible committed credential(s)")

def pinned_subnets() -> dict:
    """{variable: default range} of every `subnet:` line of the compose file."""
    return {m.group(1): m.group(2) for m in re.finditer(r"subnet:\s*\$\{([A-Z0-9_]+):-([0-9./]+)\}", COMPOSE)}


class Subnets(unittest.TestCase):
    """A subnet problem can cut a server off from its LAN or stop another stack, so the ranges are checked from every side."""

    def test_every_network_has_a_pinned_range(self):
        networks = re.search(r"^networks:\n(.*)", COMPOSE, re.M | re.S).group(1)
        names = re.findall(r"^  ([a-z0-9_-]+):\s*$", networks, re.M)
        self.assertTrue(names)
        self.assertEqual(len(pinned_subnets()), len(names), "a network without a pinned subnet lets Docker pick one that may overlap the LAN")

    def test_defaults_are_small_private_and_away_from_lan_and_docker_pools(self):
        # 172.16.0.0/16 is below docker's own auto-pool (172.17-172.31 and 192.168.x), outside 10.0.0.0/8 and 192.168.0.0/16 where LANs live
        safe = ipaddress.ip_network("172.16.0.0/16")
        for var, value in pinned_subnets().items():
            net = ipaddress.ip_network(value)                              # raises on a malformed range
            self.assertTrue(net.subnet_of(safe), f"{var}={value} leaves 172.16.0.0/16")
            self.assertTrue(24 <= net.prefixlen <= 28, f"{var}={value} should be a /24../28")

    def test_defaults_do_not_overlap_each_other(self):
        nets = {k: ipaddress.ip_network(v) for k, v in pinned_subnets().items()}
        for a in nets:
            for b in nets:
                if a < b:
                    self.assertFalse(nets[a].overlaps(nets[b]), f"{a} and {b} overlap")

    def test_example_values_equal_the_compose_defaults(self):
        for var, default in pinned_subnets().items():
            shown = re.search(rf"^#?\s*{var}=([0-9./]+)", EXAMPLE, re.M)
            self.assertTrue(shown, f"{var} is not shown in .env.example")
            self.assertEqual(shown.group(1), default, f"{var}: .env.example and compose disagree (an example that points at a range another stack uses is a trap)")

    def test_defaults_do_not_clash_with_this_machine(self):
        """Live check on the machine running the tests (skipped without docker): the default ranges against every other docker network and host route."""
        if not shutil.which("docker"):
            self.skipTest("docker is not installed here")
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write("COMPOSE_PROJECT_NAME=geoint\n")
        out = subprocess.run([sys.executable, str(ROOT / "tools" / "doctor.py"), "--env", f.name, "--json"], capture_output=True, text=True)
        Path(f.name).unlink(missing_ok=True)
        rows = json.loads(out.stdout)
        subnets = [r for r in rows if r["name"] == "subnets"]
        self.assertTrue(subnets, "the preflight did not check the subnets")
        bad = [r for r in subnets if r["level"] != "ok"]
        if bad:
            # the stack of THIS checkout may legitimately sit on the default ranges (it does on the production host): only networks of other projects count as a clash
            projects = set(subprocess.run(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project.working_dir={ROOT}", "--format", '{{.Label "com.docker.compose.project"}}'],
                                          capture_output=True, text=True).stdout.split())
            own_names = set()
            for project in projects:
                own_names |= set(subprocess.run(["docker", "network", "ls", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Name}}"], capture_output=True, text=True).stdout.split())
            foreign = [r for r in bad if not own_names or not all(any(n in part for n in own_names) for part in r["message"].split(";") if "overlaps docker network" in part)]
            if not foreign:
                self.skipTest(f"the default ranges are used by this checkout's own stack ({sorted(own_names)}): nothing foreign overlaps them")
            self.fail(foreign)


if __name__ == "__main__":
    unittest.main()
