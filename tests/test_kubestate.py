from __future__ import annotations

import pytest

from ecocontinuum.kubestate import cpu_millicores, memory_mib


@pytest.mark.parametrize("text,expected", [
    ("500m", 500.0),
    ("2", 2000.0),
    ("1500000n", 1.5),      # metrics-server reports nanocores
    ("250u", 0.25),
    (None, None),
    ("rubbish", None),
])
def test_cpu_quantities(text, expected):
    assert cpu_millicores(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("2048Mi", 2048.0),
    ("2Gi", 2048.0),
    ("1048576Ki", 1024.0),
    (None, None),
])
def test_memory_quantities(text, expected):
    assert memory_mib(text) == expected


def test_a_bare_memory_value_is_bytes():
    assert memory_mib(str(2 * 1024 * 1024)) == pytest.approx(2.0)


def test_an_unparsable_quantity_is_unobserved_not_zero():
    """Zero free memory would make every worker look full."""
    assert memory_mib("12Qi") is None
    assert cpu_millicores("") is None
