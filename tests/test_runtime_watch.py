import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import official_cpa_runtime as runtime


class RuntimeSourceWatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_config_sync_owner_disables_runtime_rebuild_and_watch(self):
        with tempfile.TemporaryDirectory(prefix="cpa-watch-") as temporary:
            source = Path(temporary) / "config.yaml"
            source.write_text("{}", encoding="utf-8")
            owner = runtime.OfficialRuntime(
                Path(temporary) / "state",
                source,
                Path(__file__).resolve(),
            )
            with patch.dict(os.environ, {"CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH": "0"}), \
                    patch.object(owner, "bound_bundle",
                                 side_effect=AssertionError("must not adopt a bundle")), \
                    patch.object(owner, "rebuild_from_source",
                                 side_effect=AssertionError("must not rebuild")), \
                    patch.object(owner, "_probe_consumer_binary",
                                 return_value=("v1.0.0", "4" * 40)) as probe:
                await owner.start(None)
                probe.assert_called_once_with()
                self.assertIsNone(owner._watch_task)
                self.assertIsNotNone(owner.client)
            await owner.close(None)


if __name__ == "__main__":
    unittest.main()
