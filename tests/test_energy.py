from __future__ import annotations

import pytest

from ecocontinuum.energy import CONTAINED_DOMAINS, EnergyWindow, counter_delta


def test_a_counter_wrap_reads_as_a_small_positive_delta():
    """RAPL counters wrap; a naive subtraction would report a huge negative."""
    assert counter_delta(before=95.0, after=5.0, maximum=100.0) == pytest.approx(10.0)


def test_a_normal_reading_is_a_plain_difference():
    assert counter_delta(before=10.0, after=25.0, maximum=100.0) == 15.0


def test_a_wrap_without_a_known_range_is_an_error_not_a_guess():
    with pytest.raises(ValueError):
        counter_delta(before=95.0, after=5.0, maximum=0.0)


def test_contained_domains_are_excluded_from_the_total():
    """core sits inside package; counting both double-counts the same silicon."""
    window = EnergyWindow(
        started_utc="a", ended_utc="b", elapsed_seconds=10.0,
        rapl_joules={"package-0": 100.0, "core": 70.0, "dram": 20.0},
        gpu_joules={"gpu-0": 50.0},
    )
    assert window.rapl_total_joules == 120.0
    assert window.total_joules == 170.0
    assert window.average_watts == pytest.approx(17.0)


def test_uncore_is_treated_as_contained_too():
    assert "uncore" in CONTAINED_DOMAINS
    window = EnergyWindow("a", "b", 1.0, {"package-0": 10.0, "uncore": 4.0}, {})
    assert window.rapl_total_joules == 10.0


def test_an_unreadable_counter_is_not_reported_as_zero(tmp_path):
    """Permission failure must not look like a measurement of nothing.

    energy_uj is root-only on kernels carrying the PLATYPUS mitigation, while
    the sibling name and range files stay world-readable, so a domain can be
    discovered and still yield no counter.
    """
    from ecocontinuum.energy import Domain, RaplUnreadable, read_rapl_joules

    missing = Domain(str(tmp_path / "absent" / "energy_uj"), "package-0", 262144.0)
    assert read_rapl_joules((missing,)) == {}          # lenient: skipped
    with pytest.raises(RaplUnreadable, match="unreadable"):
        read_rapl_joules((missing,), strict=True)      # strict: surfaced
    assert missing.readable is False


def test_a_readable_counter_reports_its_value(tmp_path):
    from ecocontinuum.energy import Domain, read_rapl_joules

    path = tmp_path / "energy_uj"
    path.write_text("2500000\n")
    domain = Domain(str(path), "package-0", 262144.0)
    assert domain.readable is True
    assert read_rapl_joules((domain,)) == {str(path): 2.5}


import pathlib  # noqa: E402


def _rapl_domain(directory, name, energy_uj, maximum_uj=262143328850):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "name").write_text(name + "\n")
    (directory / "energy_uj").write_text(str(energy_uj) + "\n")
    (directory / "max_energy_range_uj").write_text(str(maximum_uj) + "\n")
    return directory


def test_discovery_does_not_follow_the_symlinks_sysfs_points_back_at_itself(tmp_path):
    """sysfs links `subsystem` back into the device tree.

    Walking into it reaches the same counter under many paths. Aggregating
    those by domain name multiplied a live node's power by about 230, which is
    how a host drawing ~150 W was recorded at 34.9 kW.
    """
    from ecocontinuum.energy import discover_domains

    powercap = tmp_path / "powercap"
    package = _rapl_domain(powercap / "intel-rapl" / "intel-rapl:0", "package-0", 1_000_000)
    _rapl_domain(package / "intel-rapl:0:0", "core", 400_000)
    _rapl_domain(powercap / "intel-rapl" / "intel-rapl:1", "package-1", 900_000)
    # The loop sysfs really exposes.
    (package / "subsystem").symlink_to(powercap, target_is_directory=True)
    (powercap / "intel-rapl" / "driver").symlink_to(powercap, target_is_directory=True)

    domains = discover_domains(powercap)
    names = sorted(d.name for d in domains)
    assert names == ["core", "package-0", "package-1"]
    assert len({d.key for d in domains}) == len(domains)


def test_the_mmio_copy_of_a_package_is_not_counted_twice(tmp_path):
    """intel-rapl-mmio reports the same silicon through another interface."""
    from ecocontinuum.energy import discover_domains

    powercap = tmp_path / "powercap"
    _rapl_domain(powercap / "intel-rapl" / "intel-rapl:0", "package-0", 1_000_000)
    _rapl_domain(powercap / "intel-rapl-mmio" / "intel-rapl-mmio:0", "package-0", 1_000_000)

    domains = discover_domains(powercap)
    assert [d.name for d in domains] == ["package-0"]
    # The surviving domain is the msr one. Checked structurally: the temporary
    # directory this test runs in has "mmio" in its own name, so searching the
    # whole path for that substring proves nothing.
    assert pathlib.Path(domains[0].path).parent.parent.name == "intel-rapl"


def test_a_second_socket_keeps_its_own_key_for_a_repeated_domain_name(tmp_path):
    """Both packages have a child called "core"; neither may absorb the other."""
    from ecocontinuum.energy import discover_domains

    powercap = tmp_path / "powercap"
    p0 = _rapl_domain(powercap / "intel-rapl" / "intel-rapl:0", "package-0", 1_000_000)
    p1 = _rapl_domain(powercap / "intel-rapl" / "intel-rapl:1", "package-1", 900_000)
    _rapl_domain(p0 / "intel-rapl:0:0", "core", 400_000)
    _rapl_domain(p1 / "intel-rapl:1:0", "core", 350_000)

    domains = discover_domains(powercap)
    assert len(domains) == 4
    keys = {d.key for d in domains}
    assert len(keys) == 4
    # Contained domains stay recognizable by prefix, so they stay out of totals.
    assert sum(1 for d in domains if d.is_contained) == 2
