"""view_to_disk strips nulls the Designer strips — and only those.

A null inside position or props.style is an unset layout/style value the
Designer deletes on save; emitting it produces a phantom diff on every
round-trip. A null anywhere else is kept: in custom/params it is a DECLARED
property with no value yet, and in the rest of props it is a component-schema
value the Designer saves (chart series column width, axis grid minDistance).
"""
from ignition_gen_sdk.backends.project_disk import dumps_designer
from ignition_gen_sdk.models.views.view import View


def _view(root: dict) -> dict:
    return View.model_validate(
        {
            "custom": {"unset": None},
            "params": {"tagPath": None},
            "props": {"defaultSize": {"width": 100}},
            "root": root,
        }
    ).model_dump(exclude_none=True, mode="json")


def test_position_and_style_nulls_dropped_other_nulls_kept() -> None:
    from ignition_gen_sdk.serializers.view_disk import _sorted_keys

    emitted = _sorted_keys(
        _view(
            {
                "meta": {"name": "root"},
                "type": "ia.container.flex",
                "children": [
                    {
                        "meta": {"name": "Child"},
                        "type": "ia.display.label",
                        "position": {"basis": None, "grow": 1},
                        "props": {
                            "direction": None,
                            "style": {"color": None, "margin": "4px"},
                            "text": "hi",
                        },
                    },
                    {
                        "meta": {"name": "Chart"},
                        "type": "ia.chart.xy",
                        "props": {
                            "series": [
                                {"column": {"appearance": {"height": None, "width": None}}}
                            ],
                            "yAxes": [{"appearance": {"grid": {"minDistance": None}}}],
                        },
                    }
                ],
            }
        )
    )

    child = emitted["root"]["children"][0]
    assert child["position"] == {"grow": 1}, "unset position keys must go"
    assert child["props"] == {
        "direction": None,
        "style": {"margin": "4px"},
        "text": "hi",
    }, "only props.style nulls go"

    chart = emitted["root"]["children"][1]["props"]
    assert chart["series"][0]["column"]["appearance"] == {"height": None, "width": None}
    assert chart["yAxes"][0]["appearance"]["grid"] == {"minDistance": None}

    # Declared-but-empty properties keep their keys, or the declaration is lost.
    assert emitted["params"] == {"tagPath": None}
    assert emitted["custom"] == {"unset": None}


def test_dumps_designer_escapes_like_gson() -> None:
    text = dumps_designer({"expr": "if({a} = 1, 'x', \"y\") && b > c & d < e"})
    for raw in ("=", "'", ">", "<", "&"):
        assert raw not in text.split('"expr"')[1], f"{raw!r} left unescaped"
    for esc in ("\\u003d", "\\u0027", "\\u003e", "\\u003c", "\\u0026"):
        assert esc in text
    # Escaping must be lossless.
    import json

    assert json.loads(text)["expr"] == "if({a} = 1, 'x', \"y\") && b > c & d < e"


if __name__ == "__main__":
    test_position_and_style_nulls_dropped_other_nulls_kept()
    test_dumps_designer_escapes_like_gson()
    print("ok")
