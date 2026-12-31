"""Keep the shared release-admission volume initialized before its consumers."""
from pathlib import Path
import unittest
import yaml


ROOT = Path(__file__).resolve().parents[1]


class UpdaterComposeContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = yaml.safe_load((ROOT / "docs/official-cpa.compose.example.yml").read_text(encoding="utf-8"))
        cls.updater = yaml.safe_load((ROOT / "docs/official-cpa-updater.compose.example.yml").read_text(encoding="utf-8"))
        cls.services = {**cls.runtime["services"], **cls.updater["services"]}

    def test_lock_initializer_precedes_runtime_and_config_sync(self):
        init = self.services["cpa2sub2api-cutover-init"]
        init_mount = init["volumes"][0]
        self.assertEqual(init_mount, "cpa2sub2api-cutover:/var/lib/cpa-cutover")
        for name in ("official-cpa-runtime", "cpa2sub2api-config-sync"):
            service = self.services[name]
            dependency = service["depends_on"]["cpa2sub2api-cutover-init"]
            self.assertEqual(dependency["condition"], "service_completed_successfully")

    def test_updater_waits_for_lock_volume_consumers_to_start(self):
        updater = self.services["cpa2sub2api-image-updater"]
        for name in ("official-cpa-runtime", "cpa2sub2api-config-sync"):
            self.assertEqual(updater["depends_on"][name]["condition"], "service_started")
            self.assertIn("official-cpa-updater", self.services[name]["profiles"])
        self.assertIn("official-cpa-updater", self.services["cpa2sub2api-cutover-init"]["profiles"])

    def test_runtime_and_sync_mount_the_shared_lock_read_only(self):
        for name in ("official-cpa-runtime", "cpa2sub2api-config-sync"):
            mounts = self.services[name]["volumes"]
            self.assertIn("cpa2sub2api-cutover:/var/lib/cpa-cutover:ro", mounts)

    def test_every_standalone_profile_can_start_its_dependencies(self):
        for name, service in self.services.items():
            for dependency in service.get("depends_on", {}):
                with self.subTest(service=name, dependency=dependency):
                    self.assertLessEqual(set(service["profiles"]), set(self.services[dependency]["profiles"]))
        self.assertEqual(self.services["cpa2sub2api-release"]["profiles"], ["official-cpa-release"])

    def test_updater_mounts_the_shared_lock_read_only(self):
        mounts = self.services["cpa2sub2api-image-updater"]["volumes"]
        self.assertIn("cpa2sub2api-cutover:/var/lib/cpa-cutover:ro", mounts)

    def test_lock_initializer_creates_admission_and_drain_files(self):
        init = self.services["cpa2sub2api-cutover-init"]
        command = init.get("command")
        text = command if isinstance(command, str) else "\n".join(command or [])
        self.assertIn("release-admission.lock", text)
        self.assertIn("release-drain.lock", text)
        self.assertIn('for name in release-admission.lock release-drain.lock', text)


if __name__ == "__main__":
    unittest.main()
