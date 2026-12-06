from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_catalog


def make_entry(url: str) -> sync_catalog.CatalogEntry:
    return sync_catalog.CatalogEntry(
        repo_name="Marketing Budget Allocation & ROAS Decay Model",
        primary_category="marketing-media-analytics",
        navigation_categories=("marketing-media-analytics",),
        decision_question="Where should the next marketing dollar go?",
        primary_capability="Optimizes allocation under ROAS decay and risk constraints.",
        repository_url=url,
    )


class FakeResponse:
    def __init__(self, payload: dict | list):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self) -> bytes:
        return self.body


class RepositoryRenameTests(unittest.TestCase):
    @patch.object(sync_catalog, "resolve_public_repository", return_value="HyVoid/Marketing-Budget-Allocation")
    @patch.object(sync_catalog, "list_public_repository_keys", return_value={"hyvoid/marketing-budget-allocation"})
    def test_old_catalog_url_is_rewritten_after_repository_rename(self, _list_public, _resolve):
        old_url = "https://github.com/HyVoid/Marketing-Budget-Allocation-Simulator"
        entries, excluded, renamed = sync_catalog.filter_private_repositories([make_entry(old_url)])

        self.assertEqual(excluded, [])
        self.assertEqual(renamed, [(
            "hyvoid/marketing-budget-allocation-simulator",
            "hyvoid/marketing-budget-allocation",
        )])
        self.assertEqual(
            entries[0].repository_url,
            "https://github.com/HyVoid/Marketing-Budget-Allocation",
        )

    @patch.object(sync_catalog, "resolve_public_repository", return_value=None)
    @patch.object(sync_catalog, "list_public_repository_keys", return_value=set())
    def test_inaccessible_repository_is_still_excluded(self, _list_public, _resolve):
        entries, excluded, renamed = sync_catalog.filter_private_repositories([
            make_entry("https://github.com/HyVoid/Private-Or-Deleted-Repo")
        ])

        self.assertEqual(entries, [])
        self.assertEqual(excluded, ["hyvoid/private-or-deleted-repo"])
        self.assertEqual(renamed, [])

    @patch.object(sync_catalog, "resolve_public_repository")
    @patch.object(sync_catalog, "list_public_repository_keys", return_value=set())
    def test_api_verification_error_aborts_instead_of_removing_entry(self, _list_public, resolve):
        resolve.side_effect = RuntimeError("GitHub API rate limit exceeded")
        with self.assertRaisesRegex(RuntimeError, "rate limit"):
            sync_catalog.filter_private_repositories([
                make_entry("https://github.com/HyVoid/Old-Name")
            ])

    @patch.dict("os.environ", {"GITHUB_TOKEN": ""})
    @patch.object(
        sync_catalog.urllib.request,
        "urlopen",
        side_effect=[
            FakeResponse({
                "message": "Moved Permanently",
                "url": "https://api.github.com/repositories/1285868670",
            }),
            FakeResponse({
                "id": 1285868670,
                "full_name": "HyVoid/Marketing-Budget-Allocation",
                "private": False,
            }),
        ],
    )
    def test_github_stable_id_redirect_resolves_canonical_name(self, mock_urlopen):
        full_name = sync_catalog.resolve_public_repository(
            "hyvoid", "Marketing-Budget-Allocation-Simulator"
        )

        self.assertEqual(full_name, "HyVoid/Marketing-Budget-Allocation")
        self.assertEqual(mock_urlopen.call_count, 2)
        first_request = mock_urlopen.call_args_list[0].args[0]
        second_request = mock_urlopen.call_args_list[1].args[0]
        self.assertIn("/repos/hyvoid/Marketing-Budget-Allocation-Simulator", first_request.full_url)
        self.assertEqual(
            second_request.full_url,
            "https://api.github.com/repositories/1285868670",
        )

    @patch.object(
        sync_catalog.urllib.request,
        "urlopen",
        side_effect=urllib.error.HTTPError(
            "https://api.github.com/repos/HyVoid/Gone",
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"message":"Not Found"}'),
        ),
    )
    def test_404_is_treated_as_not_publicly_accessible(self, _urlopen):
        result = sync_catalog.github_api_get_json(
            "https://api.github.com/repos/HyVoid/Gone"
        )
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
