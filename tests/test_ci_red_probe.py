import os  # 故意未使用，用于 lint 红灯探针


def test_ci_red_probe_should_fail():
    assert False, "CI 红灯验收探针：此处应让 test job 变红"
