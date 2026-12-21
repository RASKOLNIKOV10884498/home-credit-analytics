"""Four ordered CSV contracts for the Home Credit application and history files.

Keep numeric values at source precision and distinguish labelled and unlabelled inputs.
"""


from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Mapping, Sequence, Tuple

BIGINT = "BIGINT"
INTEGER = "INTEGER"
SMALLINT = "SMALLINT"
NUMERIC = "NUMERIC"
TEXT = "TEXT"

# ---------------------------------------------------------------- verified CSV order

APPLICATION_TRAIN_HEADER: Tuple[str, ...] = (
    "SK_ID_CURR", "TARGET", "NAME_CONTRACT_TYPE", "CODE_GENDER", "FLAG_OWN_CAR",
    "FLAG_OWN_REALTY", "CNT_CHILDREN", "AMT_INCOME_TOTAL", "AMT_CREDIT", "AMT_ANNUITY",
    "AMT_GOODS_PRICE", "NAME_TYPE_SUITE", "NAME_INCOME_TYPE", "NAME_EDUCATION_TYPE",
    "NAME_FAMILY_STATUS", "NAME_HOUSING_TYPE", "REGION_POPULATION_RELATIVE", "DAYS_BIRTH",
    "DAYS_EMPLOYED", "DAYS_REGISTRATION", "DAYS_ID_PUBLISH", "OWN_CAR_AGE", "FLAG_MOBIL",
    "FLAG_EMP_PHONE", "FLAG_WORK_PHONE", "FLAG_CONT_MOBILE", "FLAG_PHONE", "FLAG_EMAIL",
    "OCCUPATION_TYPE", "CNT_FAM_MEMBERS", "REGION_RATING_CLIENT",
    "REGION_RATING_CLIENT_W_CITY", "WEEKDAY_APPR_PROCESS_START", "HOUR_APPR_PROCESS_START",
    "REG_REGION_NOT_LIVE_REGION", "REG_REGION_NOT_WORK_REGION", "LIVE_REGION_NOT_WORK_REGION",
    "REG_CITY_NOT_LIVE_CITY", "REG_CITY_NOT_WORK_CITY", "LIVE_CITY_NOT_WORK_CITY",
    "ORGANIZATION_TYPE", "EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3", "APARTMENTS_AVG",
    "BASEMENTAREA_AVG", "YEARS_BEGINEXPLUATATION_AVG", "YEARS_BUILD_AVG", "COMMONAREA_AVG",
    "ELEVATORS_AVG", "ENTRANCES_AVG", "FLOORSMAX_AVG", "FLOORSMIN_AVG", "LANDAREA_AVG",
    "LIVINGAPARTMENTS_AVG", "LIVINGAREA_AVG", "NONLIVINGAPARTMENTS_AVG", "NONLIVINGAREA_AVG",
    "APARTMENTS_MODE", "BASEMENTAREA_MODE", "YEARS_BEGINEXPLUATATION_MODE", "YEARS_BUILD_MODE",
    "COMMONAREA_MODE", "ELEVATORS_MODE", "ENTRANCES_MODE", "FLOORSMAX_MODE", "FLOORSMIN_MODE",
    "LANDAREA_MODE", "LIVINGAPARTMENTS_MODE", "LIVINGAREA_MODE", "NONLIVINGAPARTMENTS_MODE",
    "NONLIVINGAREA_MODE", "APARTMENTS_MEDI", "BASEMENTAREA_MEDI",
    "YEARS_BEGINEXPLUATATION_MEDI", "YEARS_BUILD_MEDI", "COMMONAREA_MEDI", "ELEVATORS_MEDI",
    "ENTRANCES_MEDI", "FLOORSMAX_MEDI", "FLOORSMIN_MEDI", "LANDAREA_MEDI",
    "LIVINGAPARTMENTS_MEDI", "LIVINGAREA_MEDI", "NONLIVINGAPARTMENTS_MEDI",
    "NONLIVINGAREA_MEDI", "FONDKAPREMONT_MODE", "HOUSETYPE_MODE", "TOTALAREA_MODE",
    "WALLSMATERIAL_MODE", "EMERGENCYSTATE_MODE", "OBS_30_CNT_SOCIAL_CIRCLE",
    "DEF_30_CNT_SOCIAL_CIRCLE", "OBS_60_CNT_SOCIAL_CIRCLE", "DEF_60_CNT_SOCIAL_CIRCLE",
    "DAYS_LAST_PHONE_CHANGE", "FLAG_DOCUMENT_2", "FLAG_DOCUMENT_3", "FLAG_DOCUMENT_4",
    "FLAG_DOCUMENT_5", "FLAG_DOCUMENT_6", "FLAG_DOCUMENT_7", "FLAG_DOCUMENT_8",
    "FLAG_DOCUMENT_9", "FLAG_DOCUMENT_10", "FLAG_DOCUMENT_11", "FLAG_DOCUMENT_12",
    "FLAG_DOCUMENT_13", "FLAG_DOCUMENT_14", "FLAG_DOCUMENT_15", "FLAG_DOCUMENT_16",
    "FLAG_DOCUMENT_17", "FLAG_DOCUMENT_18", "FLAG_DOCUMENT_19", "FLAG_DOCUMENT_20",
    "FLAG_DOCUMENT_21", "AMT_REQ_CREDIT_BUREAU_HOUR", "AMT_REQ_CREDIT_BUREAU_DAY",
    "AMT_REQ_CREDIT_BUREAU_WEEK", "AMT_REQ_CREDIT_BUREAU_MON", "AMT_REQ_CREDIT_BUREAU_QRT",
    "AMT_REQ_CREDIT_BUREAU_YEAR",
)

# The test file is the train order with TARGET removed. Derived, not transcribed, so the
# two contracts cannot drift apart.
APPLICATION_TEST_HEADER: Tuple[str, ...] = tuple(
    c for c in APPLICATION_TRAIN_HEADER if c != "TARGET"
)

PREVIOUS_APPLICATION_HEADER: Tuple[str, ...] = (
    "SK_ID_PREV", "SK_ID_CURR", "NAME_CONTRACT_TYPE", "AMT_ANNUITY", "AMT_APPLICATION",
    "AMT_CREDIT", "AMT_DOWN_PAYMENT", "AMT_GOODS_PRICE", "WEEKDAY_APPR_PROCESS_START",
    "HOUR_APPR_PROCESS_START", "FLAG_LAST_APPL_PER_CONTRACT", "NFLAG_LAST_APPL_IN_DAY",
    "RATE_DOWN_PAYMENT", "RATE_INTEREST_PRIMARY", "RATE_INTEREST_PRIVILEGED",
    "NAME_CASH_LOAN_PURPOSE", "NAME_CONTRACT_STATUS", "DAYS_DECISION", "NAME_PAYMENT_TYPE",
    "CODE_REJECT_REASON", "NAME_TYPE_SUITE", "NAME_CLIENT_TYPE", "NAME_GOODS_CATEGORY",
    "NAME_PORTFOLIO", "NAME_PRODUCT_TYPE", "CHANNEL_TYPE", "SELLERPLACE_AREA",
    "NAME_SELLER_INDUSTRY", "CNT_PAYMENT", "NAME_YIELD_GROUP", "PRODUCT_COMBINATION",
    "DAYS_FIRST_DRAWING", "DAYS_FIRST_DUE", "DAYS_LAST_DUE_1ST_VERSION", "DAYS_LAST_DUE",
    "DAYS_TERMINATION", "NFLAG_INSURED_ON_APPROVAL",
)

BUREAU_HEADER: Tuple[str, ...] = (
    "SK_ID_CURR", "SK_ID_BUREAU", "CREDIT_ACTIVE", "CREDIT_CURRENCY", "DAYS_CREDIT",
    "CREDIT_DAY_OVERDUE", "DAYS_CREDIT_ENDDATE", "DAYS_ENDDATE_FACT",
    "AMT_CREDIT_MAX_OVERDUE", "CNT_CREDIT_PROLONG", "AMT_CREDIT_SUM", "AMT_CREDIT_SUM_DEBT",
    "AMT_CREDIT_SUM_LIMIT", "AMT_CREDIT_SUM_OVERDUE", "CREDIT_TYPE", "DAYS_CREDIT_UPDATE",
    "AMT_ANNUITY",
)

# ---------------------------------------------------------------- type groups

_APPLICATION_BUILDING_PREFIXES = (
    "APARTMENTS", "BASEMENTAREA", "YEARS_BEGINEXPLUATATION", "YEARS_BUILD", "COMMONAREA",
    "ELEVATORS", "ENTRANCES", "FLOORSMAX", "FLOORSMIN", "LANDAREA", "LIVINGAPARTMENTS",
    "LIVINGAREA", "NONLIVINGAPARTMENTS", "NONLIVINGAREA",
)

APPLICATION_BIGINT = ("SK_ID_CURR",)
APPLICATION_INTEGER = (
    "CNT_CHILDREN", "DAYS_BIRTH", "DAYS_EMPLOYED", "DAYS_ID_PUBLISH", "CNT_FAM_MEMBERS",
    "DAYS_LAST_PHONE_CHANGE",
)
# Provisional INTEGER: integrality/range was verified on the assessed version only.
APPLICATION_INTEGER_PROVISIONAL = (
    "OWN_CAR_AGE", "OBS_30_CNT_SOCIAL_CIRCLE", "DEF_30_CNT_SOCIAL_CIRCLE",
    "OBS_60_CNT_SOCIAL_CIRCLE", "DEF_60_CNT_SOCIAL_CIRCLE", "AMT_REQ_CREDIT_BUREAU_HOUR",
    "AMT_REQ_CREDIT_BUREAU_DAY", "AMT_REQ_CREDIT_BUREAU_WEEK", "AMT_REQ_CREDIT_BUREAU_MON",
    "AMT_REQ_CREDIT_BUREAU_QRT", "AMT_REQ_CREDIT_BUREAU_YEAR",
)
APPLICATION_SMALLINT = (
    "TARGET", "FLAG_MOBIL", "FLAG_EMP_PHONE", "FLAG_WORK_PHONE", "FLAG_CONT_MOBILE",
    "FLAG_PHONE", "FLAG_EMAIL", "REGION_RATING_CLIENT", "REGION_RATING_CLIENT_W_CITY",
    "HOUR_APPR_PROCESS_START", "REG_REGION_NOT_LIVE_REGION", "REG_REGION_NOT_WORK_REGION",
    "LIVE_REGION_NOT_WORK_REGION", "REG_CITY_NOT_LIVE_CITY", "REG_CITY_NOT_WORK_CITY",
    "LIVE_CITY_NOT_WORK_CITY",
) + tuple("FLAG_DOCUMENT_%d" % n for n in range(2, 22))
APPLICATION_NUMERIC = (
    # Fractional source values: integer casting would lose information.
    "DAYS_REGISTRATION",
    "AMT_INCOME_TOTAL", "AMT_CREDIT", "AMT_ANNUITY", "AMT_GOODS_PRICE",
    "REGION_POPULATION_RELATIVE", "EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3",
    "TOTALAREA_MODE",
) + tuple(p + "_" + s for p in _APPLICATION_BUILDING_PREFIXES for s in ("AVG", "MODE", "MEDI"))
APPLICATION_TEXT = (
    "NAME_CONTRACT_TYPE", "CODE_GENDER", "FLAG_OWN_CAR", "FLAG_OWN_REALTY",
    "NAME_TYPE_SUITE", "NAME_INCOME_TYPE", "NAME_EDUCATION_TYPE", "NAME_FAMILY_STATUS",
    "NAME_HOUSING_TYPE", "OCCUPATION_TYPE", "WEEKDAY_APPR_PROCESS_START",
    "ORGANIZATION_TYPE", "FONDKAPREMONT_MODE", "HOUSETYPE_MODE", "WALLSMATERIAL_MODE",
    "EMERGENCYSTATE_MODE",
)

PREVIOUS_BIGINT = ("SK_ID_PREV", "SK_ID_CURR")
PREVIOUS_INTEGER = (
    "DAYS_DECISION", "SELLERPLACE_AREA", "CNT_PAYMENT", "DAYS_FIRST_DRAWING",
    "DAYS_FIRST_DUE", "DAYS_LAST_DUE_1ST_VERSION", "DAYS_LAST_DUE", "DAYS_TERMINATION",
)
PREVIOUS_SMALLINT = (
    "HOUR_APPR_PROCESS_START", "NFLAG_LAST_APPL_IN_DAY", "NFLAG_INSURED_ON_APPROVAL",
)
PREVIOUS_NUMERIC = (
    "AMT_ANNUITY", "AMT_APPLICATION", "AMT_CREDIT", "AMT_DOWN_PAYMENT", "AMT_GOODS_PRICE",
    "RATE_DOWN_PAYMENT", "RATE_INTEREST_PRIMARY", "RATE_INTEREST_PRIVILEGED",
)
PREVIOUS_TEXT = (
    "NAME_CONTRACT_TYPE", "WEEKDAY_APPR_PROCESS_START", "FLAG_LAST_APPL_PER_CONTRACT",
    "NAME_CASH_LOAN_PURPOSE", "NAME_CONTRACT_STATUS", "NAME_PAYMENT_TYPE",
    "CODE_REJECT_REASON", "NAME_TYPE_SUITE", "NAME_CLIENT_TYPE", "NAME_GOODS_CATEGORY",
    "NAME_PORTFOLIO", "NAME_PRODUCT_TYPE", "CHANNEL_TYPE", "NAME_SELLER_INDUSTRY",
    "NAME_YIELD_GROUP", "PRODUCT_COMBINATION",
)

BUREAU_BIGINT = ("SK_ID_CURR", "SK_ID_BUREAU")
BUREAU_INTEGER = (
    "DAYS_CREDIT", "CREDIT_DAY_OVERDUE", "CNT_CREDIT_PROLONG", "DAYS_CREDIT_UPDATE",
    "DAYS_CREDIT_ENDDATE", "DAYS_ENDDATE_FACT",
)
BUREAU_NUMERIC = (
    "AMT_CREDIT_MAX_OVERDUE", "AMT_CREDIT_SUM", "AMT_CREDIT_SUM_DEBT",
    "AMT_CREDIT_SUM_LIMIT", "AMT_CREDIT_SUM_OVERDUE", "AMT_ANNUITY",
)
BUREAU_TEXT = ("CREDIT_ACTIVE", "CREDIT_CURRENCY", "CREDIT_TYPE")


def _type_map(groups: Sequence[Tuple[str, Sequence[str]]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for sql_type, columns in groups:
        for column in columns:
            if column in mapping:
                raise ValueError("column %s assigned twice" % column)
            mapping[column] = sql_type
    return mapping


# ---------------------------------------------------------------- roles

@dataclass(frozen=True)
class SourceRole:
    """One required R1 input: its filename, staging table, order, types and grain."""

    name: str
    filename: str
    table: str
    header: Tuple[str, ...]
    column_types: Mapping[str, str] = field(compare=False)
    business_key: Tuple[str, ...] = ()
    parent_key: Tuple[str, ...] = ()
    parent_table: str = ""
    cohort: str = ""
    # Audit event schedule for one attempt at this source (roadmap table).
    ordinary_limit: int = 16
    protected_limit: int = 5
    cycle_allowance: int = 2

    def target_column(self, source_column: str) -> str:
        return source_column.lower()

    def sql_columns(self) -> Tuple[str, ...]:
        return tuple(self.target_column(c) for c in self.header)

    def not_null_columns(self) -> Tuple[str, ...]:
        """Keys, lineage and cohort only: every non-key source attribute stays nullable."""
        columns = list(LINEAGE_COLUMNS) + list(self.business_key)
        if self.cohort:
            columns.append("cohort")
        return tuple(columns)

    def sql_type(self, source_column: str) -> str:
        return self.column_types[source_column]


_APPLICATION_TYPES = _type_map([
    (BIGINT, APPLICATION_BIGINT),
    (INTEGER, APPLICATION_INTEGER + APPLICATION_INTEGER_PROVISIONAL),
    (SMALLINT, APPLICATION_SMALLINT),
    (NUMERIC, APPLICATION_NUMERIC),
    (TEXT, APPLICATION_TEXT),
])
_PREVIOUS_TYPES = _type_map([
    (BIGINT, PREVIOUS_BIGINT), (INTEGER, PREVIOUS_INTEGER), (SMALLINT, PREVIOUS_SMALLINT),
    (NUMERIC, PREVIOUS_NUMERIC), (TEXT, PREVIOUS_TEXT),
])
_BUREAU_TYPES = _type_map([
    (BIGINT, BUREAU_BIGINT), (INTEGER, BUREAU_INTEGER), (NUMERIC, BUREAU_NUMERIC),
    (TEXT, BUREAU_TEXT),
])

APPLICATION_TRAIN = SourceRole(
    name="application_train", filename="application_train.csv", table="stg.application",
    header=APPLICATION_TRAIN_HEADER, column_types=_APPLICATION_TYPES,
    business_key=("sk_id_curr",), cohort="train",
)
APPLICATION_TEST = SourceRole(
    name="application_test", filename="application_test.csv", table="stg.application",
    header=APPLICATION_TEST_HEADER, column_types=_APPLICATION_TYPES,
    business_key=("sk_id_curr",), cohort="test",
    # The test file carries no label, so its ordinary budget is the same complete
    # schedule; only the target rule differs.
)
PREVIOUS_APPLICATION = SourceRole(
    name="previous_application", filename="previous_application.csv",
    table="stg.previous_application", header=PREVIOUS_APPLICATION_HEADER,
    column_types=_PREVIOUS_TYPES, business_key=("sk_id_prev",),
    parent_key=("sk_id_curr",), parent_table="stg.application",
)
BUREAU = SourceRole(
    name="bureau", filename="bureau.csv", table="stg.bureau",
    header=BUREAU_HEADER, column_types=_BUREAU_TYPES, business_key=("sk_id_bureau",),
    parent_key=("sk_id_curr",), parent_table="stg.application",
)

REHEARSAL_LIMITS = (8, 3, 1)      # ordinary / protected / cycles
CONTROL_LIMITS = (1, 2, 0)        # ordinary / protected / cycles

SOURCE_ROLES: Mapping[str, SourceRole] = {
    role.filename: role for role in (
        APPLICATION_TRAIN, APPLICATION_TEST, PREVIOUS_APPLICATION, BUREAU
    )
}

# Lineage columns present on every staging table (SCHEMA_DESIGN_PROPOSAL section 5).
LINEAGE_COLUMNS: Tuple[str, ...] = ("load_run_id", "source_file_id", "source_row_number")

# Source strings that must NOT be converted to NULL or to a number.
SENTINEL_TOKENS: Tuple[str, ...] = ("XNA", "XAP", "X", "Unknown", "XAP", "not specified")

# Signed PostgreSQL integer ranges, used by the typed adapters before conversion.
INTEGER_RANGE = (-2147483648, 2147483647)
SMALLINT_RANGE = (-32768, 32767)
BIGINT_RANGE = (-9223372036854775808, 9223372036854775807)


def role_for(filename: str) -> SourceRole:
    """Explicit selection only: no discovery, no label matching, no globbing."""
    try:
        return SOURCE_ROLES[filename]
    except KeyError:
        raise UnsupportedSourceRole(
            "source role %r is not one of the four required R1 inputs" % filename
        )


class UnsupportedSourceRole(ValueError):
    pass


class ContractViolation(ValueError):
    pass


def validate_registry() -> None:
    """Every header column is typed exactly once, and the pair order agrees."""
    if len(APPLICATION_TRAIN_HEADER) != 122:
        raise ContractViolation("train header must hold 122 columns")
    if len(APPLICATION_TEST_HEADER) != 121:
        raise ContractViolation("test header must hold 121 columns")
    if len(PREVIOUS_APPLICATION_HEADER) != 37:
        raise ContractViolation("previous header must hold 37 columns")
    if len(BUREAU_HEADER) != 17:
        raise ContractViolation("bureau header must hold 17 columns")
    if APPLICATION_TEST_HEADER != tuple(
        c for c in APPLICATION_TRAIN_HEADER if c != "TARGET"
    ):
        raise ContractViolation("test order must be train order without TARGET")
    table_superset: Dict[str, Tuple[str, ...]] = {}
    for role in SOURCE_ROLES.values():
        table_superset[role.table] = max(
            table_superset.get(role.table, ()), role.header, key=len
        )
    for role in SOURCE_ROLES.values():
        if len(set(role.header)) != len(role.header):
            raise ContractViolation("%s has a repeated column" % role.filename)
        for column in role.header:
            if column not in role.column_types:
                raise ContractViolation("%s: %s has no approved type" % (role.filename, column))
        # Train and test share one type catalog and one table, so the catalog covers the
        # wider of the two orders; only that difference is tolerated.
        extra = set(role.column_types) - set(table_superset[role.table])
        if extra:
            raise ContractViolation("%s types cover unknown columns: %s" % (role.filename, sorted(extra)))


validate_registry()
