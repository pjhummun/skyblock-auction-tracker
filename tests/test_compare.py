from compare_scans import compare


def test_compare_uses_latest_pair_and_excludes_sparse_and_capped_groups():
    def row(before, after):
        return {"prices": [{"p": 10, "t": 1000}] * before + [{"p": after, "t": 3000}] * 5}

    data = {
        "lower": row(5, 9),
        "higher": row(5, 11),
        "same": row(5, 10),
        "thin": row(4, 9),
        "truncated": row(495, 8),
        "old": {"prices": [{"t": 0, "p": 1}]},
    }
    assert compare(data) == (2, {"lower": 1, "unchanged": 1, "higher": 1})
