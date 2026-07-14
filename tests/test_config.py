"""Strict project registry and repo profile contract (Task 2)."""

import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fable_session.config import (
    ConfigError,
    Profile,
    load_profile,
    resolve_project,
)

PROFILE_REL = "agent-context/profiles/fable-5.toml"

VALID_PROFILE = textwrap.dedent(
    """\
    version = 1
    product = "Internal data dashboard built with Vue and FastAPI."
    context_mode = "append"
    max_brief_bytes = 2048
    allowed_roots = ["backend", "frontend", "tests", "docs"]
    """
)


class ConfigFixture(unittest.TestCase):
    """Builds a throwaway repo + registry per test."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        (self.repo / "agent-context" / "profiles").mkdir(parents=True)
        self.write_profile(VALID_PROFILE)
        self.registry = self.base / "projects.toml"
        self.write_registry()

    def write_profile(self, content: str, rel: str = PROFILE_REL):
        (self.repo / rel).write_text(content, encoding="utf-8")

    def write_registry(self, **overrides):
        fields = {
            "repo": str(self.repo),
            "profile": PROFILE_REL,
            "model": "claude-fable-5",
            "effort": "high",
            "fallback": "stop",
            "permission_mode": "acceptEdits",
            "tmux_prefix": "ex-",
        }
        fields.update(overrides)
        lines = ["[project.example]"]
        for key, value in fields.items():
            if value is not None:
                lines.append(f'{key} = "{value}"')
        self.registry.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def resolve(self, name="example"):
        return resolve_project(name, registry_path=self.registry)


class TestResolveProject(ConfigFixture):
    def test_valid_project_resolves_paths(self):
        project = self.resolve()
        self.assertEqual(project.name, "example")
        self.assertEqual(project.repo, self.repo)
        self.assertEqual(project.profile_path, (self.repo / PROFILE_REL).resolve())
        self.assertEqual(project.model, "claude-fable-5")
        self.assertEqual(project.effort, "high")
        self.assertEqual(project.fallback, "stop")
        self.assertEqual(project.permission_mode, "acceptEdits")
        self.assertEqual(project.tmux_prefix, "ex-")

    def test_unknown_project_fails_and_names_known_projects(self):
        with self.assertRaisesRegex(ConfigError, "unknown project 'nope'.*example"):
            self.resolve("nope")

    def test_missing_registry_file_fails(self):
        with self.assertRaisesRegex(ConfigError, "registry not found"):
            resolve_project("example", registry_path=self.base / "absent.toml")

    def test_missing_repo_directory_fails(self):
        self.write_registry(repo=str(self.base / "gone"))
        with self.assertRaisesRegex(ConfigError, "repo directory does not exist"):
            self.resolve()

    def test_missing_profile_file_fails(self):
        self.write_registry(profile="agent-context/profiles/absent.toml")
        with self.assertRaisesRegex(ConfigError, "profile file does not exist"):
            self.resolve()

    def test_relative_repo_path_fails(self):
        self.write_registry(repo="relative/repo")
        with self.assertRaisesRegex(ConfigError, "repo path must be absolute"):
            self.resolve()

    def test_fallback_accepts_only_stop(self):
        for bad in ("opus", "retry", "auto", ""):
            self.write_registry(fallback=bad)
            with self.assertRaises(ConfigError):
                self.resolve()

    def test_invalid_effort_fails(self):
        self.write_registry(effort="turbo")
        with self.assertRaisesRegex(ConfigError, "effort 'turbo'"):
            self.resolve()

    def test_missing_required_key_fails(self):
        self.registry.write_text(
            f'[project.example]\nrepo = "{self.repo}"\n', encoding="utf-8"
        )
        with self.assertRaisesRegex(ConfigError, "missing required key"):
            self.resolve()

    def test_secret_like_key_fails(self):
        self.registry.write_text(
            self.registry.read_text() + 'api_token = "abc123"\n', encoding="utf-8"
        )
        with self.assertRaisesRegex(ConfigError, "secret-like key 'api_token'"):
            self.resolve()

    def test_secret_shaped_value_fails(self):
        self.write_registry(tmux_prefix=None)
        self.registry.write_text(
            # Fixture composed at runtime so this tracked file never
            # contains a credential-shaped literal.
            self.registry.read_text()
            + 'tmux_prefix = "AK' + 'IAABCDEFGHIJKLMNOP"\n',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ConfigError, "secret-shaped content"):
            self.resolve()

    def test_unknown_key_fails(self):
        self.registry.write_text(
            self.registry.read_text() + 'extra = "x"\n', encoding="utf-8"
        )
        with self.assertRaisesRegex(ConfigError, "unknown key 'extra'"):
            self.resolve()

    def test_profile_path_may_not_escape_repo(self):
        outside = self.base / "outside.toml"
        outside.write_text(VALID_PROFILE, encoding="utf-8")
        self.write_registry(profile="../outside.toml")
        with self.assertRaisesRegex(ConfigError, "repo-relative path without '..'"):
            self.resolve()

    def test_profile_symlink_may_not_escape_repo(self):
        outside = self.base / "outside.toml"
        outside.write_text(VALID_PROFILE, encoding="utf-8")
        link_rel = "agent-context/profiles/link.toml"
        (self.repo / link_rel).symlink_to(outside)
        self.write_registry(profile=link_rel)
        with self.assertRaisesRegex(ConfigError, "outside the repo"):
            self.resolve()

    def test_tmux_prefix_rejects_tmux_target_syntax(self):
        # ':' and '.' address other tmux windows/panes; never allow them.
        for bad in ("ex:", "ex.", "e x"):
            self.write_registry(tmux_prefix=bad)
            with self.assertRaises(ConfigError, msg=f"prefix {bad!r} accepted"):
                self.resolve()

    def test_tmux_prefix_rejects_whitespace_controls_and_overlength(self):
        # TOML escape sequences deliver the raw characters to the validator.
        # The prefix is validated raw (no whitespace normalization), so a
        # single trailing newline — which a '$'-anchored match would accept —
        # must be rejected, along with every other whitespace/control
        # character and overlength values.
        for esc in (
            "ex-\\n",       # trailing newline
            "ex-\\r",       # trailing carriage return
            "ex-\\t",       # trailing tab
            "ex- ",         # trailing space
            "ex\\nx",       # interior newline
            "ex\\u001bx",   # interior escape character
            "x" * 33,       # over the 32-char limit
        ):
            self.write_registry(tmux_prefix=None)
            self.registry.write_text(
                self.registry.read_text(encoding="utf-8")
                + f'tmux_prefix = "{esc}"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ConfigError, "tmux_prefix", msg=repr(esc)):
                self.resolve()

    def test_registry_replaced_by_directory_is_config_error(self):
        # is_file()-then-read would race; reading a directory must surface as
        # a handled ConfigError, never a raw OSError traceback.
        self.registry.unlink()
        self.registry.mkdir()
        with self.assertRaisesRegex(ConfigError, "cannot read project registry"):
            self.resolve()

    def test_registry_read_race_is_config_error(self):
        # The registry becomes unreadable between any precheck and the read.
        real_read_text = Path.read_text

        def racing(path, *a, **kw):
            if path == self.registry:
                raise PermissionError(13, "Permission denied")
            return real_read_text(path, *a, **kw)

        with mock.patch.object(Path, "read_text", racing):
            with self.assertRaisesRegex(ConfigError, "cannot read project registry"):
                self.resolve()

    def test_non_utf8_registry_is_config_error(self):
        self.registry.write_bytes(b"\xff\xfe not utf-8")
        with self.assertRaisesRegex(ConfigError, "cannot read project registry"):
            self.resolve()


class TestProjectNameSafety(ConfigFixture):
    """Blocker 4: hostile project names must never become run ids or paths."""

    def register_as(self, name):
        self.write_registry()
        content = self.registry.read_text(encoding="utf-8").replace(
            "[project.example]", f'[project."{name}"]'
        )
        self.registry.write_text(content, encoding="utf-8")

    def test_traversal_project_name_rejected_even_if_registered(self):
        name = "../../../../../../tmp/pwn"
        self.register_as(name)
        with self.assertRaisesRegex(ConfigError, "project name"):
            resolve_project(name, registry_path=self.registry)

    def test_hostile_project_names_rejected(self):
        hostile = (
            "", ".", "..", "a/b", "a\\b", "a.b", "a b", "a\tb", "a\nb",
            "a\x00b", "-lead", "_lead", "x" * 33,
            # Python's '$' anchor matches before one final newline; fullmatch
            # must reject trailing whitespace/control characters too.
            "example\n", "example\r", "example\t", "example ",
            "example\x0b", "example\x1b", " example",
        )
        for bad in hostile:
            with self.assertRaisesRegex(ConfigError, "project name", msg=repr(bad)):
                resolve_project(bad, registry_path=self.registry)

    def test_trailing_newline_name_rejected_even_if_registered(self):
        # Reproduces the reviewed '$'-anchor gap: a TOML-escaped key can
        # register the name "fixnl\n", but validation must reject it before
        # any registry lookup.
        self.write_registry()
        content = self.registry.read_text(encoding="utf-8").replace(
            "[project.example]", '[project."fixnl\\n"]'
        )
        self.registry.write_text(content, encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "project name"):
            resolve_project("fixnl\n", registry_path=self.registry)

    def test_safe_project_names_accepted(self):
        for good in ("example-api", "example-ui2", "A_1"):
            self.register_as(good)
            project = resolve_project(good, registry_path=self.registry)
            self.assertEqual(project.name, good)


class TestPermissionMode(ConfigFixture):
    """Blocker 5: the effective permission policy is explicit and allowlisted."""

    def test_permission_mode_is_required(self):
        self.write_registry(permission_mode=None)
        with self.assertRaisesRegex(ConfigError, "permission_mode"):
            self.resolve()

    def test_bypass_permissions_is_forbidden(self):
        self.write_registry(permission_mode="bypassPermissions")
        with self.assertRaisesRegex(ConfigError, "never bypasses"):
            self.resolve()

    def test_unknown_permission_mode_rejected(self):
        # "default" is not a real CLI 2.1.206 choice and must be rejected
        # like any other unknown mode.
        for bad in ("default", "sudo", "dangerously-skip-permissions",
                    "yolo", "AUTO", ""):
            self.write_registry(permission_mode=bad)
            with self.assertRaises(ConfigError, msg=f"mode {bad!r} accepted"):
                self.resolve()

    def test_allowlisted_modes_accepted(self):
        for mode in ("acceptEdits", "auto", "manual", "dontAsk", "plan"):
            self.write_registry(permission_mode=mode)
            self.assertEqual(self.resolve().permission_mode, mode)

    def test_surrounding_whitespace_is_normalized(self):
        # _require_str strips before validating, so the resolved value is
        # always an exact allowlist member.
        self.write_registry(permission_mode=" auto ")
        self.assertEqual(self.resolve().permission_mode, "auto")


class TestResolutionErrorContainment(ConfigFixture):
    """V3 BLOCK 3: resolve()/stat failures in containment checks must surface
    as ConfigError, never as a raw PermissionError or symlink-loop
    RuntimeError traceback."""

    RESOLVE_ERRORS = (
        PermissionError(13, "Permission denied"),
        RuntimeError("Symlink loop from '/x'"),
    )

    def raising_resolve(self, target: Path, exc: BaseException):
        real_resolve = Path.resolve

        def fake(path, *args, **kwargs):
            if path == target:
                raise exc
            return real_resolve(path, *args, **kwargs)

        return mock.patch.object(Path, "resolve", fake)

    def test_profile_resolve_errors_are_config_error(self):
        for exc in self.RESOLVE_ERRORS:
            with self.raising_resolve(self.repo / PROFILE_REL, exc):
                with self.assertRaisesRegex(
                    ConfigError, "cannot resolve", msg=repr(exc)
                ):
                    self.resolve()

    def test_repo_resolve_errors_in_resolve_project_are_config_error(self):
        for exc in self.RESOLVE_ERRORS:
            with self.raising_resolve(self.repo, exc):
                with self.assertRaisesRegex(
                    ConfigError, "cannot resolve", msg=repr(exc)
                ):
                    self.resolve()

    def test_allowed_root_resolve_errors_are_config_error(self):
        project = self.resolve()
        for exc in self.RESOLVE_ERRORS:
            with self.raising_resolve(self.repo / "backend", exc):
                with self.assertRaisesRegex(
                    ConfigError, "cannot resolve allowed root", msg=repr(exc)
                ):
                    load_profile(project)

    def test_repo_resolve_errors_in_load_profile_are_config_error(self):
        project = self.resolve()
        for exc in self.RESOLVE_ERRORS:
            with self.raising_resolve(self.repo, exc):
                with self.assertRaisesRegex(
                    ConfigError, "cannot resolve allowed root", msg=repr(exc)
                ):
                    load_profile(project)


class TestLoadProfile(ConfigFixture):
    def load(self):
        return load_profile(self.resolve())

    def test_valid_profile_loads(self):
        profile = self.load()
        self.assertIsInstance(profile, Profile)
        self.assertEqual(profile.version, 1)
        self.assertTrue(profile.product.startswith("Internal data dashboard"))
        self.assertEqual(profile.context_mode, "append")
        self.assertEqual(profile.max_brief_bytes, 2048)
        self.assertEqual(profile.allowed_roots, ("backend", "frontend", "tests", "docs"))

    def test_unsupported_version_fails(self):
        self.write_profile(VALID_PROFILE.replace("version = 1", "version = 2"))
        with self.assertRaisesRegex(ConfigError, "unsupported config version 2"):
            self.load()

    def test_allowed_roots_cannot_escape_repo(self):
        for bad in ("../sibling", "/etc", "a/../../b"):
            self.write_profile(
                VALID_PROFILE.replace(
                    'allowed_roots = ["backend", "frontend", "tests", "docs"]',
                    f'allowed_roots = ["{bad}"]',
                )
            )
            with self.assertRaises(ConfigError, msg=f"root {bad!r} accepted"):
                self.load()

    def test_empty_allowed_roots_fails(self):
        self.write_profile(
            VALID_PROFILE.replace(
                'allowed_roots = ["backend", "frontend", "tests", "docs"]',
                "allowed_roots = []",
            )
        )
        with self.assertRaisesRegex(ConfigError, "allowed_roots"):
            self.load()

    def test_invalid_context_mode_fails(self):
        self.write_profile(VALID_PROFILE.replace('"append"', '"inline"'))
        with self.assertRaisesRegex(ConfigError, "context_mode 'inline'"):
            self.load()

    def test_max_brief_bytes_bounds(self):
        for bad in (0, 128, 1_000_000):
            self.write_profile(
                VALID_PROFILE.replace("max_brief_bytes = 2048", f"max_brief_bytes = {bad}")
            )
            with self.assertRaisesRegex(ConfigError, "max_brief_bytes"):
                self.load()

    def test_secret_in_profile_fails(self):
        self.write_profile(VALID_PROFILE + 'deploy_token = "ghp_abcdefghijklmnopqrstuv"\n')
        with self.assertRaisesRegex(ConfigError, "secret-like key"):
            self.load()

    def test_multiline_product_fails(self):
        self.write_profile(
            VALID_PROFILE.replace(
                'product = "Internal data dashboard built with Vue and FastAPI."',
                'product = "Line one.\\nLine two."',
            )
        )
        with self.assertRaisesRegex(ConfigError, "single truthful sentence"):
            self.load()


class TestMaxBudgetUsd(ConfigFixture):
    """Optional `max_budget_usd`: a finite positive TOML number with a safe
    canonical decimal form, validated before any command is built. Existing
    0.2 registries without the key must remain valid."""

    def add_budget_raw(self, raw_toml_value):
        self.registry.write_text(
            self.registry.read_text(encoding="utf-8")
            + f"max_budget_usd = {raw_toml_value}\n",
            encoding="utf-8",
        )

    def test_absent_budget_stays_valid_and_records_none(self):
        # 0.2 registry without the key: still resolves, budget is None.
        project = self.resolve()
        self.assertIsNone(project.max_budget_usd)

    def test_positive_float_budget_is_accepted_with_canonical_form(self):
        from fable_session.config import format_budget_usd

        self.add_budget_raw("12.5")
        project = self.resolve()
        self.assertEqual(project.max_budget_usd, 12.5)
        self.assertEqual(format_budget_usd(project.max_budget_usd), "12.5")

    def test_positive_integer_budget_is_accepted_with_canonical_form(self):
        from fable_session.config import format_budget_usd

        self.add_budget_raw("8")
        project = self.resolve()
        self.assertEqual(project.max_budget_usd, 8)
        self.assertEqual(format_budget_usd(project.max_budget_usd), "8")

    def test_booleans_are_rejected(self):
        for raw in ("true", "false"):
            with self.subTest(raw=raw):
                self.setUp()
                self.add_budget_raw(raw)
                with self.assertRaisesRegex(ConfigError, "max_budget_usd"):
                    self.resolve()

    def test_zero_and_negative_budgets_are_rejected(self):
        for raw in ("0", "0.0", "-1", "-0.5", "-0.0"):
            with self.subTest(raw=raw):
                self.setUp()
                self.add_budget_raw(raw)
                with self.assertRaisesRegex(ConfigError, "max_budget_usd"):
                    self.resolve()

    def test_nan_and_infinities_are_rejected(self):
        for raw in ("nan", "inf", "-inf", "+inf"):
            with self.subTest(raw=raw):
                self.setUp()
                self.add_budget_raw(raw)
                with self.assertRaisesRegex(ConfigError, "max_budget_usd"):
                    self.resolve()

    def test_string_and_list_budgets_are_rejected(self):
        for raw in ('"12.5"', "[12.5]", '{ usd = 12.5 }'):
            with self.subTest(raw=raw):
                self.setUp()
                self.add_budget_raw(raw)
                with self.assertRaisesRegex(ConfigError, "max_budget_usd"):
                    self.resolve()

    def test_unsafe_exponent_representations_are_rejected(self):
        # Values whose only round-trip form is scientific notation could
        # smuggle an argv shape no one reviewed; they are refused at parse
        # time, before command construction.
        for raw in ("1e-7", "1e300", "9e99"):
            with self.subTest(raw=raw):
                self.setUp()
                self.add_budget_raw(raw)
                with self.assertRaisesRegex(ConfigError, "max_budget_usd"):
                    self.resolve()

    def test_format_budget_usd_rejects_invalid_values_directly(self):
        from fable_session.config import format_budget_usd

        for bad in (True, False, 0, -3, float("nan"), float("inf"), "5", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    format_budget_usd(bad)


if __name__ == "__main__":
    unittest.main()
