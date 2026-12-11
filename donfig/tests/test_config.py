# Copyright (c) 2018- Donfig Developers
# Copyright (c) 2014-2018, Anaconda, Inc. and contributors
from __future__ import annotations

import os
import site
import stat
import subprocess
import sys
from collections import OrderedDict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import cloudpickle
import pytest
import yaml

from donfig.config_obj import (
    Config,
    canonical_name,
    collect_env,
    collect_yaml,
    deserialize,
    expand_environment_variables,
    merge,
    serialize,
    update,
)
from donfig.utils import tmpfile

CONFIG_NAME = "mytest"
ENV_PREFIX = CONFIG_NAME.upper() + "_"


def test_canonical_name() -> None:
    c = {"foo-bar": 1, "fizz_buzz": 2}
    assert canonical_name("foo-bar", c) == "foo-bar"
    assert canonical_name("foo_bar", c) == "foo-bar"
    assert canonical_name("fizz-buzz", c) == "fizz_buzz"
    assert canonical_name("fizz_buzz", c) == "fizz_buzz"
    assert canonical_name("new-key", c) == "new-key"
    assert canonical_name("new_key", c) == "new_key"


def test_update() -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": OrderedDict({"b": 2})}
    update(b, a)
    assert b == {"x": 1, "y": {"a": 1, "b": 2}, "z": 3}

    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": {"a": 3, "b": 2}}
    update(b, a, priority="old")
    assert b == {"x": 2, "y": {"a": 3, "b": 2}, "z": 3}


def test_update_new_defaults() -> None:
    d = {"x": 1, "y": 1, "z": {"a": 1, "b": 1}}
    o = {"x": 1, "y": 2, "z": {"a": 1, "b": 2}, "c": 2, "c2": {"d": 2}}
    n = {"x": 3, "y": 3, "z": OrderedDict({"a": 3, "b": 3}), "c": 3, "c2": {"d": 3}}
    assert update(o, n, priority="new-defaults", defaults=d) == {
        "x": 3,
        "y": 2,
        "z": {"a": 3, "b": 2},
        "c": 2,
        "c2": {"d": 2},
    }
    assert update(o, n, priority="new-defaults", defaults=o) == update(o, n, priority="new")
    assert update(o, n, priority="new-defaults", defaults=None) == update(o, n, priority="old")


def test_update_defaults() -> None:
    defaults: list[Mapping[str, Any]] = [
        {"a": 1, "b": {"c": 1}},
        {"a": 2, "b": {"d": 2}},
    ]
    config = Config(CONFIG_NAME, defaults=defaults)
    current = {"a": 2, "b": {"c": 1, "d": 3}, "extra": 0}
    config.update(current)
    new = {"a": 0, "b": {"c": 0, "d": 0}, "new-extra": 0}
    config.update_defaults(new)

    assert config.defaults == [
        {"a": 1, "b": {"c": 1}},
        {"a": 2, "b": {"d": 2}},
        {"a": 0, "b": {"c": 0, "d": 0}, "new-extra": 0},
    ]
    # the caller's list is copied on init, not aliased
    assert defaults == [
        {"a": 1, "b": {"c": 1}},
        {"a": 2, "b": {"d": 2}},
    ]
    assert config.to_dict() == {"a": 0, "b": {"c": 0, "d": 3}, "extra": 0, "new-extra": 0}


def test_defaults_accepts_any_sequence() -> None:
    config = Config(CONFIG_NAME, defaults=({"a": 1}, {"b": 2}))
    assert config.to_dict() == {"a": 1, "b": 2}
    config.update_defaults({"c": 3})
    assert config.get("c") == 3


def test_merge() -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": {"b": 2}}

    expected = {"x": 2, "y": {"a": 1, "b": 2}, "z": 3}

    c = merge(a, b)
    assert c == expected


def test_config_merge() -> None:
    config = Config(CONFIG_NAME)
    config.clear()
    config.update({"x": 1, "y": {"a": 1}})
    config.merge({"y": {"b": 2}}, {"z": 3})
    assert config.to_dict() == {"x": 1, "y": {"a": 1, "b": 2}, "z": 3}


def test_collect_yaml_paths() -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": {"b": 2}}

    expected = {
        "x": 2,
        "y": {"a": 1, "b": 2},
        "z": 3,
    }

    with tmpfile(extension="yaml") as fn1:
        with tmpfile(extension="yaml") as fn2:
            with open(fn1, "w") as f:
                yaml.dump(a, f)
            with open(fn2, "w") as f:
                yaml.dump(b, f)

            config = merge(*collect_yaml(paths=[fn1, fn2]))
            assert config == expected


def test_collect_yaml_dir() -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": {"b": 2}}

    expected = {
        "x": 2,
        "y": {"a": 1, "b": 2},
        "z": 3,
    }

    with tmpfile() as dirname:
        os.mkdir(dirname)
        with open(os.path.join(dirname, "a.yaml"), mode="w") as f:
            yaml.dump(a, f)
        with open(os.path.join(dirname, "b.yaml"), mode="w") as f:
            yaml.dump(b, f)

        config = merge(*collect_yaml(paths=[dirname]))
        assert config == expected


@contextmanager
def no_read_permissions(path: str) -> Iterator[None]:
    perm_orig = stat.S_IMODE(os.stat(path).st_mode)
    perm_new = perm_orig ^ stat.S_IREAD
    try:
        os.chmod(path, perm_new)
        yield
    finally:
        os.chmod(path, perm_orig)


@pytest.mark.skipif(sys.platform == "win32", reason="Can't make writeonly file on windows")
@pytest.mark.parametrize("kind", ["directory", "file"])
def test_collect_yaml_permission_errors(tmpdir: Any, kind: str) -> None:
    a = {"x": 1, "y": 2}
    b = {"y": 3, "z": 4}

    dir_path = str(tmpdir)
    a_path = os.path.join(dir_path, "a.yaml")
    b_path = os.path.join(dir_path, "b.yaml")

    with open(a_path, mode="w") as f:
        yaml.dump(a, f)
    with open(b_path, mode="w") as f:
        yaml.dump(b, f)

    if kind == "directory":
        cant_read = dir_path
        expected: dict[str, int] = {}
    else:
        cant_read = a_path
        expected = b

    with no_read_permissions(cant_read):
        config = merge(*collect_yaml(paths=[dir_path]))
        assert config == expected


def test_collect_yaml_malformed_file(tmpdir: Any) -> None:
    dir_path = str(tmpdir)
    fil_path = os.path.join(dir_path, "a.yaml")

    with open(fil_path, mode="wb") as f:
        f.write(b"{")

    with pytest.raises(ValueError) as rec:
        collect_yaml(paths=[dir_path])
    assert repr(fil_path) in str(rec.value)
    assert "is malformed" in str(rec.value)
    assert "original error message" in str(rec.value)


def test_collect_yaml_no_top_level_dict(tmpdir: Any) -> None:
    dir_path = str(tmpdir)
    fil_path = os.path.join(dir_path, "a.yaml")

    with open(fil_path, mode="wb") as f:
        f.write(b"[1234]")

    with pytest.raises(ValueError) as rec:
        collect_yaml(paths=[dir_path])
    assert repr(fil_path) in str(rec.value)
    assert "is malformed" in str(rec.value)
    assert "must have a dict" in str(rec.value)


def test_env() -> None:
    env = {
        ENV_PREFIX + "A_B": "123",
        ENV_PREFIX + "C": "True",
        ENV_PREFIX + "D": "hello",
        ENV_PREFIX + "E__X": "123",
        ENV_PREFIX + "E__Y": "456",
        ENV_PREFIX + "F": '[1, 2, "3"]',
        ENV_PREFIX + "G": "/not/parsable/as/literal",
        "FOO": "not included",
    }

    expected = {
        "a_b": 123,
        "c": True,
        "d": "hello",
        "e": {"x": 123, "y": 456},
        "f": [1, 2, "3"],
        "g": "/not/parsable/as/literal",
    }

    res = collect_env(CONFIG_NAME.upper() + "_", env)
    assert res == expected


def test_env_case_sensitive() -> None:
    env = {
        ENV_PREFIX + "ABC": "uppercase value",
        ENV_PREFIX + "abc": "lowercase value",
        ENV_PREFIX + "Mixed_Key": "123",
        ENV_PREFIX + "MSG__CHANNEL": "VIS",
        ENV_PREFIX + "MSG__sub_Key": "True",
        "OTHER_KEY": "not included",
    }

    res = collect_env(ENV_PREFIX, env, case_sensitive=True)
    assert res == {
        "ABC": "uppercase value",
        "abc": "lowercase value",
        "Mixed_Key": 123,
        "MSG": {"CHANNEL": "VIS", "sub_Key": True},
    }

    # default behavior still lowercases keys
    res_lower = collect_env(ENV_PREFIX, {ENV_PREFIX + "MSG__CHANNEL": "VIS"})
    assert res_lower == {"msg": {"channel": "VIS"}}


def test_config_env_case_sensitive() -> None:
    env = {
        "myproject_ABC": "another uppercase value",
        "myproject_abc": "another lowercase value",
        "myproject_MSG__Channel_Name": "IR",
        "MYPROJECT_ABC": "ignored prefix",
    }
    config = Config(
        "myproject",
        paths=[],
        env=env,
        env_prefix="myproject_",
        env_case_sensitive=True,
    )
    assert config.get("ABC") == "another uppercase value"
    assert config.get("abc") == "another lowercase value"
    assert config.get("MSG.Channel_Name") == "IR"
    assert config.get("MSG.Channel-Name") == "IR"
    assert "msg" not in config

    # YAML with uppercase/mixed-case keys overridden by case-sensitive env vars
    yaml_data = {"MSG": {"Channel_Name": "VIS", "scale": 1}, "MTG": {"mode": "day"}}
    with tmpfile(extension="yaml") as fn:
        with open(fn, "w") as f:
            yaml.dump(yaml_data, f)

        collected = config.collect(
            paths=[fn], env={"myproject_MSG__Channel_Name": "IR", "myproject_MTG__mode": "night"}
        )
        assert collected == {"MSG": {"Channel_Name": "IR", "scale": 1}, "MTG": {"mode": "night"}}

        config.refresh(paths=[fn], env={"myproject_MSG__Channel_Name": "WV"})
        assert config.to_dict() == {"MSG": {"Channel_Name": "WV", "scale": 1}, "MTG": {"mode": "day"}}

    # Serialization preserves env_case_sensitive
    unpickled = cloudpickle.loads(cloudpickle.dumps(config))
    assert unpickled.env_case_sensitive is True


def test_config_env_case_sensitive_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_PREFIX + "MSG__CHANNEL", "IR")
    config_cs = Config(CONFIG_NAME, paths=[], env_case_sensitive=True)
    assert config_cs.get("MSG.CHANNEL") == "IR"
    assert "msg" not in config_cs

    config_default = Config(CONFIG_NAME, paths=[])
    assert config_default.get("msg.channel") == "IR"
    assert "MSG" not in config_default


def test_collect() -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 2, "z": 3, "y": {"b": 2}}
    env: dict[str, Any] = {ENV_PREFIX + "W": 4}

    expected = {
        "w": 4,
        "x": 2,
        "y": {"a": 1, "b": 2},
        "z": 3,
    }

    config = Config(CONFIG_NAME)
    with tmpfile(extension="yaml") as fn1:
        with tmpfile(extension="yaml") as fn2:
            with open(fn1, "w") as f:
                yaml.dump(a, f)
            with open(fn2, "w") as f:
                yaml.dump(b, f)

            result = config.collect([fn1, fn2], env=env)
            assert result == expected


def test_collect_env_none() -> None:
    os.environ[ENV_PREFIX + "FOO"] = "bar"
    config = Config(CONFIG_NAME)
    try:
        result = config.collect([])
        assert result == {"foo": "bar"}
    finally:
        del os.environ[ENV_PREFIX + "FOO"]


def test_get() -> None:
    test_config = Config(CONFIG_NAME)
    test_config.config = {"x": 1, "y": {"a": 2}}

    assert test_config.get("x") == 1
    assert test_config["x"] == 1
    assert test_config.get("y.a") == 2
    assert test_config["y.a"] == 2
    assert test_config.get("y.b", 123) == 123
    with pytest.raises(KeyError):
        test_config.get("y.b")
    with pytest.raises(KeyError):
        test_config["y.b"]


def test_contains() -> None:
    test_config = Config(CONFIG_NAME)
    test_config.config = {"x": 1, "y": {"a": 2}}

    assert "x" in test_config
    assert "y.a" in test_config
    assert "y.b" not in test_config


def test_ensure_file(tmpdir: Any) -> None:
    a = {"x": 1, "y": {"a": 1}}
    b = {"x": 123}

    source = os.path.join(str(tmpdir), "source.yaml")
    dest = os.path.join(str(tmpdir), "dest")
    destination = os.path.join(dest, "source.yaml")

    with open(source, "w") as f:
        yaml.dump(a, f)

    config = Config(CONFIG_NAME)
    config.ensure_file(source=source, destination=dest, comment=False)

    with open(destination) as f:
        result = yaml.safe_load(f)
    assert result == a

    # don't overwrite old config files
    with open(source, "w") as f:
        yaml.dump(b, f)

    config.ensure_file(source=source, destination=dest, comment=False)

    with open(destination) as f:
        result = yaml.safe_load(f)
    assert result == a

    os.remove(destination)

    # Write again, now with comments
    config.ensure_file(source=source, destination=dest, comment=True)

    with open(destination) as f:
        text = f.read()
    assert "123" in text

    with open(destination) as f:
        result = yaml.safe_load(f)
    assert not result


def test_set() -> None:
    config = Config(CONFIG_NAME)
    with config.set(abc=123):
        assert config.config["abc"] == 123
        with config.set(abc=456):
            assert config.config["abc"] == 456
        assert config.config["abc"] == 123

    assert "abc" not in config.config

    with config.set({"abc": 123}):
        assert config.config["abc"] == 123
    assert "abc" not in config.config

    with config.set({"abc.x": 1, "abc.y": 2, "abc.z.a": 3}):
        assert config.config["abc"] == {"x": 1, "y": 2, "z": {"a": 3}}
    assert "abc" not in config.config

    config.config = {}
    config.set({"abc.x": 123})
    assert config.config["abc"]["x"] == 123


def test_set_kwargs() -> None:
    config = Config(CONFIG_NAME)
    with config.set(foo__bar=1, foo__baz=2):
        assert config.config["foo"] == {"bar": 1, "baz": 2}
    assert "foo" not in config.config

    # Mix kwargs and dict, kwargs override
    with config.set({"foo.bar": 1, "foo.baz": 2}, foo__buzz=3, foo__bar=4):
        assert config.config["foo"] == {"bar": 4, "baz": 2, "buzz": 3}
    assert "foo" not in config.config

    # Mix kwargs and nested dict, kwargs override
    with config.set({"foo": {"bar": 1, "baz": 2}}, foo__buzz=3, foo__bar=4):
        assert config.config["foo"] == {"bar": 4, "baz": 2, "buzz": 3}
    assert "foo" not in config.config


def test_set_nested() -> None:
    config = Config(CONFIG_NAME)
    with config.set({"abc": {"x": 123}}):
        assert config.config["abc"] == {"x": 123}
        with config.set({"abc.y": 456}):
            assert config.config["abc"] == {"x": 123, "y": 456}
        assert config.config["abc"] == {"x": 123}
    assert "abc" not in config.config


def test_set_hard_to_copyables() -> None:
    import threading

    config = Config(CONFIG_NAME)
    with config.set(x=threading.Lock()):
        with config.set(y=1):
            pass


@pytest.mark.parametrize("mkdir", [True, False])
def test_ensure_file_directory(mkdir: bool, tmpdir: Any) -> None:
    a = {"x": 1, "y": {"a": 1}}

    source = os.path.join(str(tmpdir), "source.yaml")
    dest = os.path.join(str(tmpdir), "dest")

    with open(source, "w") as f:
        yaml.dump(a, f)

    if mkdir:
        os.mkdir(dest)

    config = Config(CONFIG_NAME)
    config.ensure_file(source=source, destination=dest)

    assert os.path.isdir(dest)
    assert os.path.exists(os.path.join(dest, "source.yaml"))


def test_ensure_file_defaults_to_TEST_CONFIG_directory(tmpdir: Any) -> None:
    a = {"x": 1, "y": {"a": 1}}
    source = os.path.join(str(tmpdir), "source.yaml")
    with open(source, "w") as f:
        yaml.dump(a, f)

    config = Config("test")
    destination = os.path.join(str(tmpdir), "test")
    PATH = config.main_path
    try:
        config.main_path = destination
        config.ensure_file(source=source)
    finally:
        config.main_path = PATH

    assert os.path.isdir(destination)
    [fn] = os.listdir(destination)
    assert os.path.split(fn)[1] == os.path.split(source)[1]


def test_rename() -> None:
    config = Config(CONFIG_NAME)
    aliases = {"foo_bar": "foo.bar"}
    config.config = {"foo-bar": 123}
    config.rename(aliases)
    assert config.config == {"foo": {"bar": 123}}


def test_refresh() -> None:
    defaults: list[Mapping[str, Any]] = []
    config = Config(CONFIG_NAME, defaults=defaults)

    config.update_defaults({"a": 1})
    assert config.config == {"a": 1}

    config.refresh(paths=[], env={ENV_PREFIX + "B": "2"})
    assert config.config == {"a": 1, "b": 2}

    config.refresh(paths=[], env={ENV_PREFIX + "C": "3"})
    assert config.config == {"a": 1, "c": 3}


@pytest.mark.parametrize(
    "inp,out",
    [
        ("1", "1"),
        (1, 1),
        ("$FOO", "foo"),
        ([1, "$FOO"], [1, "foo"]),
        ((1, "$FOO"), (1, "foo")),
        ({1, "$FOO"}, {1, "foo"}),
        ({"a": "$FOO"}, {"a": "foo"}),
        ({"a": "A", "b": [1, "2", "$FOO"]}, {"a": "A", "b": [1, "2", "foo"]}),
    ],
)
def test_expand_environment_variables(inp: Any, out: Any) -> None:
    try:
        os.environ["FOO"] = "foo"
        assert expand_environment_variables(inp) == out
    finally:
        del os.environ["FOO"]


def test_env_var_canonical_name(monkeypatch: pytest.MonkeyPatch) -> None:
    value = 3
    monkeypatch.setenv(ENV_PREFIX + "A_B", str(value))
    config = Config(CONFIG_NAME)

    assert config.get("a_b") == value
    assert config.get("a-b") == value


def test_get_set_canonical_name() -> None:
    c = {"x-y": {"a_b": 123}}
    config = Config(CONFIG_NAME)
    config.update(c)

    keys = ["x_y.a_b", "x-y.a-b", "x_y.a-b"]
    for k in keys:
        assert config.get(k) == 123

    with config.set({"x_y": {"a-b": 456}}):
        for k in keys:
            assert config.get(k) == 456

    # No change to new keys in sub dicts
    with config.set({"x_y": {"a-b": {"c_d": 1}, "e-f": 2}}):
        assert config.get("x_y.a-b") == {"c_d": 1}
        assert config.get("x_y.e_f") == 2


@pytest.mark.parametrize("key", ["custom_key", "custom-key"])
def test_get_set_roundtrip(key: str) -> None:
    value = 123
    config = Config(CONFIG_NAME)
    with config.set({key: value}):
        assert config.get("custom_key") == value
        assert config.get("custom-key") == value


def test_merge_none_to_dict() -> None:
    assert merge({"a": None, "c": 0}, {"a": {"b": 1}}) == {"a": {"b": 1}, "c": 0}


def test_pprint(capsys: pytest.CaptureFixture[str]) -> None:
    test_config = Config(CONFIG_NAME)
    test_config.config = {"x": 1, "y": {"a": 2}}
    test_config.pprint()
    cap_out = capsys.readouterr()[0]
    assert cap_out == """{'x': 1, 'y': {'a': 2}}\n"""


def test_to_dict() -> None:
    test_config = Config(CONFIG_NAME)
    test_config.config = {"x": 1, "y": {"a": 2}}
    d = test_config.to_dict()
    assert d == test_config.config
    # make sure we copied
    d["z"] = 3
    d["y"]["b"] = 4
    assert d != test_config.config
    assert d["y"] != test_config.config["y"]


def test_path_includes_site_prefix() -> None:
    command = (
        "import site, os; "
        'prefix = os.path.join("include", "this", "path"); '
        "site.PREFIXES.append(prefix); "
        "from donfig import Config; "
        f"config = Config('{CONFIG_NAME}'); "
        "print(config.paths); "
        f'assert os.path.join(prefix, "etc", "{CONFIG_NAME}") in config.paths'
    )

    subprocess.check_call([sys.executable, "-c", command])


def test__get_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # These settings, if present, would interfere with these tests
    # We temporarily remove them to avoid interference from the
    # machine where tests are being run.
    monkeypatch.delenv("MYPKG_CONFIG", raising=False)
    monkeypatch.delenv("MYPKG_ROOT_CONFIG", raising=False)
    monkeypatch.setattr(site, "PREFIXES", [])

    expected = [
        "/etc/mypkg",
        os.path.join(sys.prefix, "etc", "mypkg"),
        os.path.join(os.path.expanduser("~"), ".config", "mypkg"),
    ]
    config = Config("mypkg")
    assert config.paths == expected
    assert len(config.paths) == len(set(config.paths))  # No duplicate paths

    with monkeypatch.context() as m:
        m.setenv("MYPKG_CONFIG", "foo-bar")
        config = Config("mypkg")
        paths = config.paths
        assert paths == expected + ["foo-bar"]
        assert len(paths) == len(set(paths))

    with monkeypatch.context() as m:
        m.setenv("MYPKG_ROOT_CONFIG", "foo-bar")
        config = Config("mypkg")
        paths = config.paths
        assert paths == ["foo-bar"] + expected[1:]
        assert len(paths) == len(set(paths))

    with monkeypatch.context() as m:
        prefix = os.path.join("include", "this", "path")
        m.setattr(site, "PREFIXES", site.PREFIXES + [prefix])
        config = Config("mypkg")
        paths = config.paths
        assert os.path.join(prefix, "etc", "mypkg") in paths
        assert len(paths) == len(set(paths))


def test_paths_not_mutated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MYPKG_CONFIG", "foo-bar")
    paths = ["/etc/mypkg"]
    config = Config("mypkg", paths=paths)
    assert config.paths == ["/etc/mypkg", "foo-bar"]
    # the caller's list is copied on init, not aliased
    assert paths == ["/etc/mypkg"]


def test_serialization() -> None:
    config = Config(CONFIG_NAME)
    config.set(one_key="one_value")
    new_config = cloudpickle.loads(cloudpickle.dumps(config))
    assert new_config.get("one_key") == "one_value"


def test_deprecations_rename() -> None:
    config = Config(CONFIG_NAME, deprecations={"fuse_ave_width": "optimization.fuse.ave-width"})
    with pytest.warns(Warning) as info, config.set(fuse_ave_width=123):
        assert config.get("optimization.fuse.ave-width") == 123

    assert "optimization.fuse.ave-width" in str(info[0].message)


def test_deprecations_removed() -> None:
    config = Config(CONFIG_NAME, deprecations={"fuse_ave_width": None})
    with pytest.raises(ValueError):
        config.set(fuse_ave_width=123)


def test_config_serialization_functions() -> None:
    serialized = serialize({"array": {"svg": {"size": 150}}})
    config_dict = deserialize(serialized)
    assert config_dict["array"]["svg"]["size"] == 150


def test_config_object_serialization() -> None:
    config = Config(CONFIG_NAME)
    config.set({"array.svg.size": 150})
    ser_config = config.serialize()
    deser_dict = deserialize(ser_config)
    deser_config = Config(CONFIG_NAME)
    deser_config.update(deser_dict)
    assert deser_config.get("array.svg.size") == 150


def test_config_inheritance(monkeypatch: pytest.MonkeyPatch) -> None:
    ser_dict = serialize({"array": {"svg": {"size": 150}}})
    monkeypatch.setenv(f"{ENV_PREFIX}_INTERNAL_INHERIT_CONFIG", ser_dict)
    config = Config(CONFIG_NAME)
    assert config.get("array.svg.size") == 150
