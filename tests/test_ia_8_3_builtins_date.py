"""system.date in the 8.3 builtin list matches the live docs (grouped add*/get*/*Between pages expanded)."""
from ignition_gen_sdk.validation._ia_8_3_builtins import SYSTEM_FUNCTIONS_8_3


def test_system_date_functions_are_real_names():
    date = {f for f in SYSTEM_FUNCTIONS_8_3 if f.startswith("system.date.")}
    for name in ("millisBetween", "secondsBetween", "daysBetween", "addDays", "getHour24",
                 "getTimezoneOffset", "getQuarter", "addMillis"):
        assert "system.date." + name in date
    # crawl artifacts: index slugs, not functions
    assert not date & {"system.date.add", "system.date.between", "system.date.get",
                       "system.date.getTmezoneOffset"}
    assert len(date) == 43
