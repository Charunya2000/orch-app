"""
Medicare Companion – Member Data (Oracle DB)
─────────────────────────────────────────────
Queries the MBE Oracle database for real member data by MRN.

Connection:
    Host    : scan-pzendb181x.pldc.kp.org
    Port    : 1521
    Service : mbed03.pldc.kp.org

Data sources
------------
Member data lives in unrelated source systems that are queried
INDEPENDENTLY and merged in Python:

  * HCFA_QUERY – sc_base.*                    (membership profile)
  * PEP_QUERY  – mbestaging.mbe_pep_application_data (PEP enrollment request)
  * BEQ_QUERY  – mbestaging.mbe_pep_beq_resp_data (CMS BEQ response)

They are run as separate statements on purpose. A member can exist in one
source but not the others (e.g. a brand-new member has a CMS BEQ record but
no HCFA membership row yet, or a BEQ response whose enrollment row has a
blank prefix). Joining them made one side the mandatory anchor, so missing
data in that side silently dropped the rest. The PEP and BEQ tables were
originally a single MBE query, but missing/partial PEP enrollment rows were
suppressing the BEQ, so they too are now queried independently. Splitting
the queries lets each source return on its own.

Field descriptions are intentionally kept OUT of the SQL (they used to be
inline `'... text ...' AS <col>_rag_context` columns that doubled the size of
the SELECT). They now live in COLUMN_DESCRIPTIONS and are re-attached to the
result as `<column>_rag_context` entries after the query runs, so the LLM
still receives them without cluttering the query.
"""

import logging
import oracledb

import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.config import Config

global_config = Config()
logger = logging.getLogger(__name__)


# ── HCFA / membership side (sc_base.*) ───────────────────────────────────────
# Returns the MP_* member-profile columns. Independent of the MBE side.
HCFA_QUERY = """
WITH
SCB_MRN AS (
    SELECT
        name_id,
        TEXT1 AS MRN
    FROM sc_base.hcfa_name_org
    WHERE @SCB_MRN_WHERE@
),

SCB_N AS (
    SELECT
        n.name_id,
        n.name_first,
        n.name_mi,
        n.name_last,
        n.birth_date,
        n.gender
    FROM sc_base.name n
    WHERE n.name_id IN (
        SELECT name_id
        FROM SCB_MRN
    )
),

SCB_NA AS (
    SELECT
        name_id,
        start_date,
        address_type,
        address1,
        address2,
        city,
        state,
        zip,
        zip_4,
        county
    FROM (
        SELECT
            na.name_id,
            na.start_date,
            na.address_type,
            na.address1,
            na.address2,
            na.city,
            na.state,
            na.zip,
            na.zip_4,
            na.county,
            ROW_NUMBER() OVER (
                PARTITION BY na.name_id
                ORDER BY na.start_date DESC NULLS LAST
            ) AS rn
        FROM sc_base.name_address na
        WHERE na.name_id IN (
            SELECT name_id
            FROM SCB_MRN
        )
    )
    WHERE rn = 1
),

SCB_NPN AS (
    SELECT
        name_id,
        MAX(CASE WHEN phone_type = 'Home' THEN phone_number END) AS home_phone,
        MAX(CASE WHEN phone_type = 'Work' THEN phone_number END) AS work_phone
    FROM sc_base.name_phone_numbers
    WHERE phone_type IN ('Home', 'Work')
      AND name_id IN (
            SELECT name_id
            FROM SCB_MRN
      )
    GROUP BY name_id
),

SCB_NE AS (
    SELECT
        name_id,
        email_address
    FROM sc_base.name_email
    WHERE name_id IN (
        SELECT name_id
        FROM SCB_MRN
    )
),

SCB_HNO AS (
    SELECT
        name_id,
        TEXT6,
        TEXT2,
        TEXT1,
        MBI,
        LANGUAGE,
        TEXT16,
        TEXT23,
        SIGNATURE_DATE,
        ENTER_DATE,
        DATE6,
        ORG_ID,
        PBP_ID,
        PLAN,
        ENROLL_ASSISTANCE_RELATIONSHIP,
        ENROLL_ASSISTANCE_NPN,
        TEXT3,
        DATE7,
        PREMIUM_WITHHOLD,
        LONG_TERM_INST_IND,
        MEDICAID_IND,
        SECONDARY_RX_INS_IND,
        SECONDARY_RX_ID,
        SECONDARY_RX_GROUP
    FROM sc_base.hcfa_name_org
    WHERE name_id IN (
        SELECT name_id
        FROM SCB_MRN
    )
    @SCB_HNO_PREFIX_AND@
),

SCB_NC AS (
    SELECT
        name_id,
        MAX(CONTACT_TYPE) AS CONTACT_TYPE,
        MAX(RELATION) AS RELATION
    FROM sc_base.name_contact
    WHERE name_id IN (
        SELECT name_id
        FROM SCB_MRN
    )
    GROUP BY name_id
)

SELECT
    SCB_N.name_first                              AS MP_member_first_name,
    SCB_N.name_mi                                 AS MP_member_middle,
    SCB_N.name_last                               AS MP_member_last_name,
    SCB_N.birth_date                              AS MP_birth_date,
    SCB_N.gender                                  AS MP_gender,
    SCB_HNO.TEXT6                                 AS MP_region,
    SCB_HNO.TEXT2                                 AS MP_mrn_prefix,
    SCB_HNO.TEXT1                                 AS MP_mrn,
    SCB_HNO.MBI                                   AS MP_mbi,
    SCB_NA.start_date                             AS MP_address_start_date,
    SCB_NA.address_type                           AS MP_address_type,
    SCB_NA.address1                               AS MP_home_addr1,
    SCB_NA.address2                               AS MP_home_addr2,
    SCB_NA.city                                   AS MP_home_city,
    SCB_NA.state                                  AS MP_home_state,
    SCB_NA.zip                                    AS MP_home_zip,
    SCB_NA.zip_4                                  AS MP_home_zip_4,
    SCB_NA.county                                 AS MP_home_county,
    SCB_NPN.home_phone                            AS MP_home_phone_number,
    SCB_NPN.work_phone                            AS MP_work_phone_number,
    SCB_NE.email_address                          AS MP_email_address,
    COALESCE(SCB_HNO.LANGUAGE, SCB_HNO.TEXT16)    AS MP_spoken_language,
    SCB_HNO.TEXT23                                AS MP_language_attributes,
    SCB_HNO.SIGNATURE_DATE                        AS MP_signature_date,
    --SCB_HNO.ENTER_DATE                            AS MP_date_market_received,
    --SCB_HNO.DATE6                                 AS MP_group_stamp_date,
    SCB_HNO.ORG_ID                                AS MP_contract_number,
    SCB_HNO.PBP_ID                                AS MP_pbp_id,
    --SCB_HNO.PLAN                                  AS MP_product,
    SCB_HNO.ENROLL_ASSISTANCE_RELATIONSHIP        AS MP_relationship_to_enrollee,
    SCB_HNO.ENROLL_ASSISTANCE_NPN                 AS MP_national_producer_number,
    SCB_HNO.TEXT3                                 AS MP_medicaid_id,
    SCB_HNO.DATE7                                 AS MP_requested_eff_date,
    SCB_HNO.PREMIUM_WITHHOLD                      AS MP_premium_withhold_flag,
    SCB_HNO.LONG_TERM_INST_IND                    AS MP_long_term_inst_ind,
    SCB_HNO.MEDICAID_IND                          AS MP_medicaid_indicator,
    SCB_HNO.SECONDARY_RX_INS_IND                  AS MP_secondary_coverage_indicator,
    SCB_HNO.SECONDARY_RX_ID                       AS MP_secondary_rx_id,
    SCB_HNO.SECONDARY_RX_GROUP                    AS MP_secondary_rx_group,
    SCB_NC.CONTACT_TYPE                           AS MP_contact_type,
    SCB_NC.RELATION                               AS MP_contact_relation
--    SCB_PAL.PRIMARY                               AS MP_primary_product_name,
--    SCB_PAL.SECONDARY                             AS MP_secondary_product_name,
--    SCB_PAL.INTERNAL_CODE                         AS MP_coverage_type
FROM SCB_N
INNER JOIN SCB_MRN
    ON SCB_N.name_id = SCB_MRN.name_id
LEFT JOIN SCB_HNO
    ON SCB_N.name_id = SCB_HNO.name_id
LEFT JOIN SCB_NA
    ON SCB_N.name_id = SCB_NA.name_id
LEFT JOIN SCB_NPN
    ON SCB_N.name_id = SCB_NPN.name_id
LEFT JOIN SCB_NE
    ON SCB_N.name_id = SCB_NE.name_id
LEFT JOIN SCB_NC
    ON SCB_N.name_id = SCB_NC.name_id
--LEFT JOIN sc_base.PACKAGE_LIBRARY SCB_PAL    
--    ON SCB_HNO.PLAN = SCB_PAL.package_id
"""


# ── PEP side (mbestaging.mbe_pep_user_data) ──────────────────────────────────
# Returns the pep_application_data / pep_user_inputs_* enrollment-request columns (plus the staging
# channel). Independent of both the HCFA side and the BEQ side.
#
# The "latest row" filters are done with ROW_NUMBER() in the PUD/PSS CTEs
# instead of a `WHERE pss.create_date = (SELECT MAX ...)` predicate. Putting
# such a predicate on a LEFT-JOINed table silently turns the outer join into
# an inner join, so a member with a PUD row but no staging-status row used to
# lose data. Pre-reducing PSS to its latest row and LEFT JOINing it keeps the
# staging status optional.
PEP_QUERY = """
WITH
PAD_ALL AS (
    -- Every enrollment submission matching the member. A member/HIC/MRN can
    -- have many submissions over time. Keeping an unfiltered base lets the
    -- latest-per-MRN PEP row be picked below.
    SELECT PAD.*
    FROM mbestaging.mbe_pep_application_data PAD
    WHERE RTRIM(PAD.hic_number) = :mbi
--    WHERE RTRIM(pud.mrn) = :mrn          AND RTRIM(pud.mrn_prefix) = :prefix
),

PAD AS (
    -- Latest enrollment PER MRN — used for the PEP user-input columns.
    -- A member/HIC can have several MRNs over time; keeping latest-per-MRN
    -- (rather than a single global latest row) lets the Python merge combine
    -- data spread across a member's MRNs.
    SELECT *
    FROM (
        SELECT
            p.*,
            ROW_NUMBER() OVER (
                PARTITION BY p.mrn
                ORDER BY p.create_date DESC NULLS LAST
            ) AS PAD_rn
        FROM PAD_ALL p
    )
    WHERE PAD_rn = 1
),

PSS AS (
    SELECT
        pep_id,
        channel_id
    FROM (
        SELECT
            pss.pep_id,
            pss.channel_id,
            ROW_NUMBER() OVER (
                PARTITION BY pss.hic_number
                ORDER BY pss.create_date DESC NULLS LAST
            ) AS pss_rn
        FROM mbestaging.mbe_pep_staging_status pss
        WHERE pss.pep_id IN (SELECT pep_id FROM PAD_ALL)
    )
    WHERE pss_rn = 1
),

PAL_RANKED AS (
    -- PACKAGE_LIBRARY can have more than one active row per org_id/code
    -- (e.g. two product_type options for the same contract/plan). Rank
    -- them so the pivot below can split them into option1/option2 columns
    -- instead of duplicating rows.
    SELECT
        PAL.*,
        ROW_NUMBER() OVER (
            PARTITION BY PAL.org_id, PAL.code
            ORDER BY PAL.PRODUCT_TYPE
        ) AS pal_rn
    FROM sc_base.PACKAGE_LIBRARY PAL
    WHERE PAL.EFFECTIVE_END IS NULL
        AND PAL.INTERNAL_CODE != 'BD' --this makes the product lookup portion of this query only work for new enrollments!!
),

PAL_PIVOT AS (
    SELECT
        org_id,
        code,
        MAX(CASE WHEN pal_rn = 1 THEN "PRIMARY" END)       AS plan_name_option1,
        MAX(CASE WHEN pal_rn = 2 THEN "PRIMARY" END)       AS plan_name_option2,
        MAX(CASE WHEN pal_rn = 1 THEN SECONDARY END)       AS product_name_option1,
        MAX(CASE WHEN pal_rn = 2 THEN SECONDARY END)    AS product_name_option2,
        MAX(CASE WHEN pal_rn = 1 THEN INTERNAL_CODE END)   AS coverage_type,
        MAX(CASE WHEN pal_rn = 1 THEN PRODUCT_TYPE END)    AS product_type_option1,
        MAX(CASE WHEN pal_rn = 2 THEN PRODUCT_TYPE END)    AS product_type_option2,
        MAX(CASE WHEN pal_rn = 1 THEN EFFECTIVE_END END)   AS product_effective_end
    FROM PAL_RANKED
    GROUP BY org_id, code
)

SELECT
    MPUD.soc_sec                       AS PEP_User_Inputs_soc_sec,
    PAD.first_name                    AS PEP_Application_Data_member_first_name,
    PAD.last_name                     AS PEP_Application_Data_member_last_name,
    PAD.middle_name                   AS PEP_Application_Data_member_middle,
    PAD.birth_date                    AS PEP_Application_Data_birth_date,
    PAD.gender                        AS PEP_Application_Data_gender,
    PAD.region                        AS PEP_Application_Data_region,
    PAD.mrn_prefix                    AS PEP_Application_Data_prefix,
    PAD.mrn                           AS PEP_Application_Data_mrn,
    PAD.hic_number                    AS PEP_Application_Data_hic_number,
    PAD.home_addr1                    AS PEP_Application_Data_home_addr1,
    PAD.home_addr2                    AS PEP_Application_Data_home_addr2,
    PAD.home_city                     AS PEP_Application_Data_home_city,
    PAD.home_state                    AS PEP_Application_Data_home_state,
    PAD.home_zip                      AS PEP_Application_Data_home_zip,
    PAD.home_zip_4                    AS PEP_Application_Data_home_zip_4,
    PAD.home_county                   AS PEP_Application_Data_home_county,
    PAD.home_phone_number             AS PEP_Application_Data_home_phone_number,
    PAD.email_address                 AS PEP_Application_Data_email_address,
    PAD.language                      AS PEP_Application_Data_language,
    PAD.language_attributes           AS PEP_Application_Data_language_attributes,
    PAD.signature_date                AS PEP_Application_Data_signature_date,
    PAD.date_market_received          AS PEP_Application_Data_date_market_received,
    PAD.group_stamp_date              AS PEP_Application_Data_group_stamp_date,
    PAD.contact_type                  AS PEP_Application_Data_contact_type,
    PAD.contact_type                  AS PEP_Application_Data_contact_relation,
    pss.channel_id                    AS PEP_Application_Data_channel_id,
    PAD.contract_number               AS PEP_Application_Data_contract_number,
    PAD.pbp_id                        AS PEP_Application_Data_pbp_id,
--    mpud.product                       AS PEP_User_Inputs_product,
    PAD.relationship_to_enrollee      AS PEP_Application_Data_relationship_to_enrollee,
    PAD.national_producer_number      AS PEP_Application_Data_national_producer_number,
    PAD.medicaid_id                   AS PEP_Application_Data_medicaid_id,
    PAD.medicaid_indicator            AS PEP_Application_Data_medicaid_indicator,
    PAD.requested_effective_date      AS PEP_Application_Data_requested_eff_date,
    PAD.premium_withhold_flag         AS PEP_Application_Data_premium_withhold_flag,
    PAD.sep_attestation1              AS PEP_Application_Data_sep_attestation1,
    PAD.sep_attestation1_startdate    AS PEP_Application_Data_sep_attestation1_startdate,
    PAD.sep_attestation1_enddate      AS PEP_Application_Data_sep_attestation1_enddate,
    PAD.sep_attestation2              AS PEP_Application_Data_sep_attestation2,
    PAD.sep_attestation2_startdate    AS PEP_Application_Data_sep_attestation2_startdate,
    PAD.sep_attestation2_enddate      AS PEP_Application_Data_sep_attestation2_enddate,
    PAD.secondary_coverage_indicator  AS PEP_Application_Data_secondary_coverage_indicator,
    PAD.secondary_rx_id               AS PEP_Application_Data_secondary_rx_id,
    PAD.secondary_rx_group            AS PEP_Application_Data_secondary_rx_group,
    PAL.plan_name_option1             AS PEP_Application_Data_plan_name_option1,
    PAL.plan_name_option2             AS PEP_Application_Data_plan_name_option2,
    PAL.product_name_option1          AS PEP_Application_Data_product_name_option1,
    PAL.product_name_option2          AS PEP_Application_Data_product_name_option2,
    PAL.coverage_type                 AS PEP_Application_Data_coverage_type,
    PAL.product_type_option1          AS PEP_Application_Data_product_type_option1,
    PAL.product_type_option2          AS PEP_Application_Data_product_type_option2
FROM PAD PAD
LEFT JOIN PSS pss
    ON PAD.pep_id = pss.pep_id
LEFT JOIN MBESTAGING.MBE_PEP_USER_DATA MPUD
    ON PAD.pep_id = MPUD.pep_id
LEFT JOIN PAL_PIVOT PAL
    ON PAD.contract_number = PAL.org_id
        AND PAD.pbp_id = PAL.code 
"""


# ── BEQ side (mbestaging.mbe_pep_beq_resp_data) ─────────────────────────
# Returns the BEQ_Response_* CMS BEQ columns. Queried INDEPENDENTLY of the PEP
# enrollment data so missing/partial PEP rows cannot suppress the BEQ.
#
# The BEQ table has no MRN column, so the member is keyed differently per
# search type (injected via @BEQ_SOURCE@):
#   * MRN searches resolve the member's pep_ids through mbe_pep_user_data by
#     MRN ONLY (prefix intentionally relaxed) – the enrollment row that carries
#     the BEQ sometimes has a blank/absent mrn_prefix, and a strict prefix match
#     would hide the BEQ entirely.
#   * MBI searches filter the BEQ table directly on its own hic_number column,
#     needing no enrollment row at all (also catches BEQ rows with no PEP row).
# The latest BEQ per member key is kept via ROW_NUMBER().
BEQ_QUERY = """
WITH
BRD AS (
    SELECT *
    FROM (
        SELECT
            src.*,
            ROW_NUMBER() OVER (
                PARTITION BY src.brd_key
                ORDER BY src.create_date DESC NULLS LAST
            ) AS brd_rn
        FROM (
            @BEQ_SOURCE@
        ) src
    )
    WHERE brd_rn = 1
)

SELECT
    brd.pep_id                        AS BEQ_Response_pep_id,
    brd.hic_number                    AS BEQ_Response_hic_number,
    brd.med_first_name                AS BEQ_Response_med_first_name,
    brd.med_last_name                 AS BEQ_Response_med_last_name,
    brd.med_middle                    AS BEQ_Response_med_middle,
    brd.birth_date                    AS BEQ_Response_birth_date,
    brd.gender                        AS BEQ_Response_gender,
    brd.prior_part_cd_ind             AS BEQ_Response_prior_part_d_ind,
    brd.copay_category1               AS BEQ_Response_copay_category1,
    brd.subsidy_level1                AS BEQ_Response_subsidy_level1,
    brd.subsidy_start_date1           AS BEQ_Response_subsidy_start_date1,
    brd.subsidy_end_date1             AS BEQ_Response_subsidy_end_date1,
    brd.part_a_entitlement_date       AS BEQ_Response_part_a_entitlement_date,
    brd.part_b_effective_date         AS BEQ_Response_part_b_effective_date,
    brd.part_d_entitlement_date       AS BEQ_Response_part_d_entitlement_date,
    brd.mbi                           AS BEQ_Response_mbi,
    brd.incarceration_start_date_1    AS BEQ_Response_incarceration_start_date_1,
    brd.incarceration_end_date_1      AS BEQ_Response_incarceration_end_date_1,
    brd.not_lawful_start_date_1       AS BEQ_Response_not_lawful_start_date_1,
    brd.not_lawful_end_date_1         AS BEQ_Response_not_lawful_end_date_1
FROM BRD brd
"""


# ── Field descriptions (kept out of the SQL) ─────────────────────────────────
# Keyed by the lower-cased result-column name. These are re-attached to the
# result dict as "<column>_rag_context" entries so the LLM formatter can render
# them inline with each value. Keeping them here instead of in the SELECT keeps
# the queries readable.
COLUMN_DESCRIPTIONS = {
    # ── HCFA member profile (MP_*) ───────────────────────────────────────────
    "mp_member_first_name": "First Name. First name as provided by the member on the enrollment request.",
    "mp_member_middle": "Middle Initial. Middle initial or middle name as provided by the member on the enrollment request.",
    "mp_member_last_name": "Last Name. Last name as provided by the member on the enrollment request.",
    "mp_birth_date": "Date of Birth. Date of birth as provided by the member.",
    "mp_gender": "Sex. Gender as provided by the member on the enrollment request.",
    "mp_region": "Region. Membership region associated with the member.",
    "mp_mrn_prefix": "MRN Prefix. Prefix portion of the Medical Record Number.",
    "mp_mrn": "MRN. Medical Record Number identifying the member.",
    "mp_mbi": "MBI. Medicare Beneficiary Identifier (Medicare Number) associated with the member.",
    "mp_address_start_date": "Address Start Date. Start date of the provided residence address, matching the enrollment receipt date.",
    "mp_address_type": "Address Type. Type of address provided, such as permanent, temporary, or mailing.",
    "mp_home_addr1": "Address Line 1. Primary residence address provided by the member.",
    "mp_home_addr2": "Address Line 2. Secondary residence address information such as apartment, suite, or unit.",
    "mp_home_city": "Home City. City associated with the member residence address.",
    "mp_home_state": "Home State. State associated with the member residence address.",
    "mp_home_zip": "Home ZIP Code. Five digit ZIP code associated with the member residence address.",
    "mp_home_zip_4": "Home ZIP Plus 4. Extended ZIP code associated with the member residence address.",
    "mp_home_county": "Home County. County associated with the member residence address.",
    "mp_home_phone_number": "Home Phone. Primary phone number provided by the member.",
    "mp_work_phone_number": "Work Phone. Work phone number provided by the member.",
    "mp_email_address": "Email Address. Email address provided by the member for communication purposes.",
    "mp_spoken_language": "Language. Preferred spoken language selected by the member.",
    "mp_language_attributes": "Accessibility Format. Preferred communication or accessibility format, such as large print or Braille.",
    "mp_signature_date": "Signature Date. Date the member signed the enrollment request.",
    # "mp_date_market_received": "Receipt Date. Date the enrollment request was received by the health plan.",
    # "mp_group_stamp_date": "Group Stamp Date. Date the enrollment request was stamped or recorded by the employer or group.",
    "mp_contract_number": "Contract Number. CMS contract number associated with the selected Medicare plan.",
    "mp_pbp_id": "PBP. Plan Benefit Package identifier associated with the selected plan.",
    # "mp_product": "Product. Plan product selected by the member on the enrollment request.",
    "mp_relationship_to_enrollee": "Relationship to Enrollee. Relationship of the applicant to the primary enrollee.",
    "mp_national_producer_number": "National Producer Number. Identifier of the licensed agent or broker assisting with enrollment.",
    "mp_medicaid_id": "Medicaid Number. Medicaid identification number associated with the member.",
    "mp_requested_eff_date": "Requested Effective Date. Effective date for coverage requested by the member.",
    "mp_premium_withhold_flag": "Payment Option. Selected premium payment option or premium withholding method.",
    "mp_long_term_inst_ind": "LTI Indicator. Indicator of long-term institutional status.",
    "mp_medicaid_indicator": "Medicaid Indicator. Indicates whether the member is eligible for Medicaid benefits.",
    "mp_secondary_coverage_indicator": "Secondary RX Indicator. Indicates whether the member has secondary prescription drug coverage.",
    "mp_secondary_rx_id": "Secondary RX ID Number. Identifier associated with secondary prescription drug coverage.",
    "mp_secondary_rx_group": "Secondary RX Group Number. Group number associated with secondary prescription drug coverage.",
    "mp_contact_type": "Membership Contact Type. Type of contact associated with the membership, such as authorized representative.",
    "mp_contact_relation": "Membership Contact Relationship. Relationship of the contact person to the member.",
    # "MP_primary_product_name": "Primary Product Name. Name of the primary Medicare plan product associated with the member. Used in conjunction with the secondary product name.",
    # "MP_secondary_product_name": "Secondary Product Name. Name of the secondary Medicare plan product associated with the member. Used in conjunction with the primary product name.",
    # "MP_coverage_type": "Coverage Type. Internal code representing the type of coverage associated with the member's Medicare plan.",

    # ── PEP user data / enrollment request (pep_application_data / pep user inputs_*) ───────────────
    "pep_user_inputs_soc_sec": "Social Security Number as provided by the member on the enrollment request.",
    "pep_application_data_member_first_name": "First Name. First name as provided by the member on the enrollment request.",
    "pep_application_data_member_last_name": "Last Name. Last name as provided by the member on the enrollment request.",
    "pep_application_data_member_middle": "Middle Initial. Middle initial or middle name as provided by the member on the enrollment request.",
    "pep_application_data_birth_date": "Date of Birth. Date of birth as provided by the member.",
    "pep_application_data_gender": "Sex. Gender as provided by the member on the enrollment request.",
    "pep_application_data_region": "Region. Membership region associated with the member.",
    "pep_application_data_prefix": "MRN Prefix. Prefix portion of the Medical Record Number.",
    "pep_application_data_mrn": "MRN. Medical Record Number identifying the member.",
    "pep_application_data_hic_number": "MBI. Medicare Beneficiary Identifier (Medicare Number) associated with the member.",
    "pep_application_data_home_addr1": "Address Line 1. Primary residence address provided by the member.",
    "pep_application_data_home_addr2": "Address Line 2. Secondary residence address information such as apartment, suite, or unit.",
    "pep_application_data_home_city": "Home City. City associated with the member residence address.",
    "pep_application_data_home_state": "Home State. State associated with the member residence address.",
    "pep_application_data_home_zip": "Home ZIP Code. Five digit ZIP code associated with the member residence address.",
    "pep_application_data_home_zip_4": "Home ZIP Plus 4. Extended ZIP code associated with the member residence address.",
    "pep_application_data_home_county": "Home County. County associated with the member residence address.",
    "pep_application_data_home_phone_number": "Home Phone. Primary phone number provided by the member.",
    "pep_application_data_email_address": "Email Address. Email address provided by the member for communication purposes.",
    "pep_application_data_language": "Language. Preferred spoken language selected by the member.",
    "pep_application_data_language_attributes": "Accessibility Format. Preferred communication or accessibility format, such as large print or Braille.",
    "pep_application_data_signature_date": "Signature Date. Date the member signed the enrollment request.",
    "pep_application_data_date_market_received": "Receipt Date. Date the enrollment request was received by the health plan.",
    "pep_application_data_group_stamp_date": "Group Stamp Date. Date the enrollment request was stamped or recorded by the employer or group.",
    "pep_application_data_contact_type": "Membership Contact Type. Type of contact associated with the membership, such as authorized representative.",
    "pep_application_data_contact_relation": "Membership Contact Relationship. Relationship of the contact person to the member.",
    "pep_application_data_channel_id": "Enrollment Mechanism. Method by which the enrollment was submitted, such as paper, online, telephonic, broker-assisted, or other enrollment channels.",
    "pep_application_data_contract_number": "Contract Number. CMS contract number associated with the selected Medicare plan.",
    "pep_application_data_pbp_id": "PBP. Plan Benefit Package identifier associated with the selected plan.",
    # "pep_user_inputs_product": "Product. Plan product selected by the member on the enrollment request.",
    "pep_application_data_relationship_to_enrollee": "Relationship to Enrollee. Relationship of the applicant to the primary enrollee.",
    "pep_application_data_national_producer_number": "National Producer Number. Identifier of the licensed agent or broker assisting with enrollment.",
    "pep_application_data_medicaid_id": "Medicaid Number. Medicaid identification number associated with the member.",
    "pep_application_data_medicaid_indicator": "Medicaid Indicator. Indicates whether the member is eligible for Medicaid benefits.",
    "pep_application_data_requested_eff_date": "Requested Effective Date. Effective date for coverage requested by the member.",
    "pep_application_data_premium_withhold_flag": "Payment Option. Selected premium payment option or premium withholding method.",
    "pep_application_data_sep_attestation1": "SEP Attestation 1. Member attestation supporting Special Election Period eligibility.",
    "pep_application_data_sep_attestation1_startdate": "SEP Attestation 1 Start Date. Effective start date associated with SEP Attestation 1.",
    "pep_application_data_sep_attestation1_enddate": "SEP Attestation 1 End Date. Effective end date associated with SEP Attestation 1.",
    "pep_application_data_sep_attestation2": "SEP Attestation 2. Secondary member attestation supporting Special Election Period eligibility.",
    "pep_application_data_sep_attestation2_startdate": "SEP Attestation 2 Start Date. Effective start date associated with SEP Attestation 2.",
    "pep_application_data_sep_attestation2_enddate": "SEP Attestation 2 End Date. Effective end date associated with SEP Attestation 2.",
    "pep_application_data_secondary_coverage_indicator": "Secondary RX Indicator. Indicates whether the member has secondary prescription drug coverage.",
    "pep_application_data_secondary_rx_id": "Secondary RX ID Number. Identifier associated with secondary prescription drug coverage.",
    "pep_application_data_secondary_rx_group": "Secondary RX Group Number. Group number associated with secondary prescription drug coverage.",
    "pep_application_data_plan_name_option1": "Plan Name (Option 1). Name of the plan associated with the member. Pairs with the Option 1 product name and product type.",
    "pep_application_data_plan_name_option2": "Plan Name (Option 2). Second plan name associated with the member, present only when the contract and PBP is offered as more than one product option. Pairs with the Option 2 product name and product type.",
    "pep_application_data_product_name_option1": "Product Name (Option 1). Human-readable product name for the member's plan. This is the product name that should be surfaced to the user. Pairs with the Option 1 plan name and product type.",
    "pep_application_data_product_name_option2": "Product Name (Option 2). Second human-readable product name, present only when the contract and PBP is offered as more than one product option. Pairs with the Option 2 plan name and product type.",
    "pep_application_data_coverage_type": "Coverage Type. Internal code representing the type of coverage associated with the member's Medicare plan.",
    "pep_application_data_product_type_option1": "Product Type (Option 1). Internal description of the product type for the member's Medicare plan — either Medicare Advantage or Medicare Advantage Plus. Associates ONLY with the Option 1 plan/product names.",
    "pep_application_data_product_type_option2": "Product Type (Option 2). Internal description of the second product type — either Medicare Advantage or Medicare Advantage Plus — present only when the contract and PBP is offered as more than one product option. Associates ONLY with the Option 2 plan/product names.",

    # ── CMS BEQ response (BEQ_Response_*) ────────────────────────────────────
    "beq_response_pep_id": "PEP ID. Internal PEP identifier used to join the BEQ response data back to the PEP user data record.",
    "beq_response_hic_number": "Medicare Number. Medicare Beneficiary Indicator as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_med_first_name": "First Name. First name as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_med_last_name": "Last Name. Last name as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_med_middle": "Middle Name. Middle initial or middle name as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_birth_date": "Date of Birth. Date of birth as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_gender": "Gender. Gender as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_prior_part_d_ind": "Prior Part D Enrollment. Indicator (Y/N) of whether the beneficiary was previously enrolled in a Part D plan, as provided by CMS via Batch Eligibility Query (BEQ). Despite the source field being named 'Prior Part CD Ind', this reflects Part D enrollment only.",
    "beq_response_copay_category1": "Copay Category 1. Most recent Low-Income Subsidy (LIS) copay category as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_subsidy_level1": "Subsidy Level 1. Most recent Low-Income Subsidy (LIS) level as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_subsidy_start_date1": "Subsidy Level 1 Start Date. Start date of the most recent LIS subsidy level as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_subsidy_end_date1": "Subsidy Level 1 End Date. End date of the most recent LIS subsidy level as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_part_a_entitlement_date": "Part A Start Date. Start date of Medicare Part A coverage as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_part_b_effective_date": "Part B Start Date. Start date of Medicare Part B coverage as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_part_d_entitlement_date": "Part D Start Date. Start date of Medicare Part D coverage as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_mbi": "Medicare Number. Current Medicare Beneficiary Identifier (MBI) for the member as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_incarceration_start_date_1": "Incarcerated Start Date. Start date of beneficiary incarceration status as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_incarceration_end_date_1": "Incarcerated End Date. End date of beneficiary incarceration status as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_not_lawful_start_date_1": "Unlawfully Present Start Date. Start date of not lawfully present status as provided by CMS via Batch Eligibility Query (BEQ).",
    "beq_response_not_lawful_end_date_1": "Unlawfully Present End Date. End date of not lawfully present status as provided by CMS via Batch Eligibility Query (BEQ).",
}


def _get_connection():
    """Create an Oracle DB connection using thin mode (no Oracle Client needed)."""
    dsn = f"{global_config.MBE_DB_HOST}:{global_config.MBE_DB_PORT}/{global_config.MBE_DB_SERVICE}"
    return oracledb.connect(
        user=global_config.MBE_DB_USER,
        password=global_config.MBE_DB_PW,
        dsn=dsn,
    )


def _run_query(conn, query: str, params: dict):
    """Execute a query and return (rows, lower-cased column names).

    Only the bind names actually present in `query` are passed through:
    oracledb raises DPY-4008 if the params dict contains a bind that the SQL
    text does not reference. The three sources share one params dict but use
    different binds (e.g. the MRN BEQ query uses only :mrn, not :prefix), so
    each query is given just the binds it references.
    """
    cursor = conn.cursor()
    try:
        bound = {name: val for name, val in params.items() if f":{name}" in query}
        cursor.execute(query, bound)
        columns = [col[0].lower() for col in cursor.description]
        rows = cursor.fetchall()
        return rows, columns
    finally:
        cursor.close()


def _merge_rows(result: dict, rows, columns) -> None:
    """
    Merge query rows into `result`, keeping the first non-null value per column.

    Every selected column is represented (as None when absent) so the caller
    always sees the full field set, even when a source returns no rows.
    """
    for col in columns:
        result.setdefault(col, None)
    for row in rows:
        row_dict = dict(zip(columns, row))
        for key, val in row_dict.items():
            if result.get(key) is None and val is not None:
                result[key] = val


def get_member_data(member_id: str) -> dict:
    """
    Query the MBE Oracle database for member data by MRN or MBI.

    The HCFA membership side (sc_base.*), the PEP enrollment side
    (mbe_pep_user_data) and the BEQ side (mbe_pep_beq_resp_data) are queried
    INDEPENDENTLY and merged in Python, so a member present in only one source
    (e.g. a new member with a CMS BEQ record but no HCFA/PEP row, or a BEQ
    whose enrollment row has a blank prefix) still returns data.

    Detection:
      - An MRN is any prefix + dash + digits ("00-92394491", "NCR-12345").
        It is split on the dash into prefix + numeric MRN for the lookup.
      - Anything without a dash is treated as an MBI (Medicare Beneficiary
        Identifier). Both queries filter only on the MBI / HIC_NUMBER columns
        and ignore MRN / prefix.

    Returns a dict with member fields (plus `<field>_rag_context` descriptions),
    or an empty dict if the member is found in neither source.
    """
    member_id = (member_id or "").strip()
    is_mbi = "-" not in member_id

    if is_mbi:
        # MBI lookup: filter on MBI (HCFA) / HIC_NUMBER (MBE); no MRN/prefix.
        # These columns are fixed-width CHAR and are space-padded, so a bind
        # variable (VARCHAR2) uses non-padded comparison and would never match.
        # RTRIM the column so the bound value compares correctly.
        mbi_value = member_id.upper()
        hcfa_query = (
            HCFA_QUERY
            .replace("@SCB_MRN_WHERE@", "RTRIM(MBI) = :mbi")
            .replace("@SCB_HNO_PREFIX_AND@", "")
        )
        pep_query = PEP_QUERY.replace("@PEP_WHERE@", "RTRIM(pud.hic_number) = :mbi")
        # BEQ filters its own hic_number column directly – no enrollment row
        # needed, so a BEQ response with no PEP row is still found.
        beq_query = BEQ_QUERY.replace(
            "@BEQ_SOURCE@",
            "SELECT brd.*, RTRIM(brd.hic_number) AS brd_key\n"
            "            FROM mbestaging.mbe_pep_beq_resp_data brd\n"
            "            WHERE RTRIM(brd.hic_number) = :mbi",
        )
        params = {"mbi": mbi_value}
        log_id = f"MBI={mbi_value}"
    else:
        # MRN lookup: filter on TEXT1/MRN plus TEXT2/mrn_prefix.
        if "-" in member_id:
            prefix, mrn_value = member_id.split("-", 1)
        else:
            prefix, mrn_value = "", member_id
        prefix = prefix.strip().upper()
        mrn_value = mrn_value.strip()
        # TEXT1/TEXT2 (and pud.mrn/pud.mrn_prefix) are fixed-width CHAR columns
        # and are space-padded. A VARCHAR2 bind uses non-blank-padded comparison
        # and would fail to match padded values (shorter MRNs leave trailing
        # spaces), so RTRIM the columns exactly as the MBI branch does.
        hcfa_query = (
            HCFA_QUERY
            .replace("@SCB_MRN_WHERE@", "RTRIM(TEXT1) = :mrn")
            .replace("@SCB_HNO_PREFIX_AND@", "AND RTRIM(TEXT2) = :prefix")
        )
        pep_query = PEP_QUERY.replace(
            "@PEP_WHERE@",
            "RTRIM(pud.mrn) = :mrn\n          AND RTRIM(pud.mrn_prefix) = :prefix",
        )
        # BEQ resolves pep_ids by MRN ONLY (prefix relaxed): the enrollment row
        # that carries the BEQ sometimes has a blank/absent mrn_prefix, so a
        # strict prefix match would hide the BEQ.
        beq_query = BEQ_QUERY.replace(
            "@BEQ_SOURCE@",
            "SELECT brd.*, pi.mrn AS brd_key\n"
            "            FROM mbestaging.mbe_pep_beq_resp_data brd\n"
            "            JOIN (\n"
            "                SELECT pep_id, mrn\n"
            "                FROM mbestaging.mbe_pep_application_data pud\n"
            "                WHERE RTRIM(pud.mrn) = :mrn\n"
            "            ) pi ON brd.pep_id = pi.pep_id",
        )
        params = {"mrn": mrn_value, "prefix": prefix}
        log_id = f"MRN={member_id}"

    result: dict = {}
    found_any = False
    try:
        conn = _get_connection()
        try:
            for source, query in (
                ("HCFA", hcfa_query),
                ("PEP", pep_query),
                ("BEQ", beq_query),
            ):
                rows, columns = _run_query(conn, query, params)
                if rows:
                    found_any = True
                else:
                    logger.info(f"No {source} rows for {log_id}")
                _merge_rows(result, rows, columns)
        finally:
            conn.close()
    except Exception as e:
        logger.exception(f"Oracle query failed for {log_id}: {e}")
        return {}

    if not found_any:
        logger.warning(f"No member data found for {log_id}")
        return {}

    # Stringify dates/datetimes (and any other non-primitive values) so the
    # data renders cleanly for the LLM.
    for key, val in list(result.items()):
        if val is not None and not isinstance(val, (str, int, float)):
            result[key] = str(val)

    # Re-attach the field descriptions (kept out of the SQL) as companion
    # "<column>_rag_context" entries the LLM formatter renders inline.
    for key in list(result.keys()):
        desc = COLUMN_DESCRIPTIONS.get(key)
        if desc:
            result[f"{key}_rag_context"] = desc

    logger.info(f"Found member data for {log_id}, mrn_col={result.get('mp_mrn')}")
    return result

