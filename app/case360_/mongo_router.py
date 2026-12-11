
import ssl
import certifi
from pymongo import MongoClient
from datetime import datetime
import uuid
from fastapi import APIRouter
from pydantic import BaseModel

from app.config import Config
global_config = Config()
import logging

mongo_router = APIRouter()

class MongoRequest(BaseModel):
    nuid: str

@mongo_router.post("/mongo_route")
async def mongo_route(request: MongoRequest):
    nuid = request.nuid
    client = None
    try:
        # Get MongoDB connection details from config
        mongodb_uri = global_config.AZURE_COSMOS_STRING
        db_name = global_config.MONGODB_DB_NAME
        collection_name = global_config.MONGODB_COLLECTION_NAME
      
        if not mongodb_uri:
            logging.warning(f"MONGODB_URI not configured in config.properties or environment")
            raise ValueError(f"MongoDB connection string (MONGODB_URI) not configured")
        

        try:
            # client = MongoClient(mongodb_uri, serverSelectionTimeoutMS=5000)
            client = MongoClient(mongodb_uri, tls=True, tlsCAFile=certifi.where(), serverSelectionTimeoutMS=20000, connectTimeoutMS=20000, socketTimeoutMS=20000)
            client.admin.command('ping')            
            db = client[db_name]
            collection = db[collection_name]
            logging.info(f"Successfully connected to MongoDB")
        except Exception as conn_error:
            logging.error(f"Failed to connect to MongoDB: {conn_error}")
            raise ValueError(f"MongoDB connection failed: {str(conn_error)}")
        
        try:
            PREM_QUERY_INDON = """
                WITH MEMBER_COVERAGES AS (
                    SELECT DISTINCT TPC.COVERAGE_ID, TPC.EFFECTIVE_START_DATE, TPC.EFFECTIVE_END_DATE
                    FROM MEMBER_USER.TAP_PERSON_COVERAGE TPC
                    WHERE TPC.MRN_NUMBER = CASE
                            WHEN :region_code = 'NCR' THEN '11' || REGEXP_REPLACE(:mrn, '^[A-Z]+', '')
                            WHEN :region_code = 'SCR' THEN '00' || REGEXP_REPLACE(:mrn, '^[A-Z]+', '')
                            ELSE REGEXP_REPLACE(:mrn, '^[A-Z]+', '')
                        END
                    AND TPC.EFFECTIVE_START_DATE != TPC.EFFECTIVE_END_DATE
                    AND TPC.REGION_CODE = :region_code
                    AND TPC.PERSON_COVERED IN ('Y', 'P')
                    AND TPC.RECORD_STATUS_CODE = 'C'
                ),
                BASE_DATA AS (
                    SELECT 
                        TCPR.COVERAGE_ID,
                        TCPR.EFFECTIVE_START_DATE         AS COVERAGE_START_DATE_1,
                        CASE
                            WHEN TCPR.EFFECTIVE_END_DATE IS NULL THEN DATE '4000-12-31'
                            ELSE TCPR.EFFECTIVE_END_DATE
                        END                               AS COVERAGE_END_DATE_1,
                        TCPR.PREMIUM_RATE                AS GROSS_PREMIUM,
                        TCPR.EXCHANGE_APTC_AMOUNT        AS APTC,
                        TCPR.EXCHANGE_STATE_AMOUNT         AS STATE_SUBSIDY,
                        TCPR.EXCHANGE_TRIBAL_AMOUNT      AS TRIBAL_SUBSIDY,
                        TCPR.EXCHANGE_RESPONSIBILITY_AMOUNT AS NET_PREMIUM
                    FROM MEMBER_COVERAGES MC
                    JOIN MEMBER_USER.TAP_COVERAGE_PREMIUM_RATE TCPR
                        ON TCPR.COVERAGE_ID = MC.COVERAGE_ID
                    WHERE TCPR.RECORD_STATUS_CODE = 'C'
                    AND TCPR.EFFECTIVE_START_DATE < NVL(MC.EFFECTIVE_END_DATE, DATE '4000-12-31')
                    GROUP BY
                        TCPR.COVERAGE_ID,
                        TCPR.EFFECTIVE_START_DATE,
                        TCPR.EFFECTIVE_END_DATE,
                        TCPR.PREMIUM_RATE,
                        TCPR.EXCHANGE_APTC_AMOUNT,
                        TCPR.EXCHANGE_STATE_AMOUNT,
                        TCPR.EXCHANGE_TRIBAL_AMOUNT,
                        TCPR.EXCHANGE_RESPONSIBILITY_AMOUNT
                    ORDER BY COVERAGE_START_DATE_1, COVERAGE_END_DATE_1 NULLS LAST
                ),
                FINAL_DATES AS (
                    SELECT
                        COVERAGE_ID,
                        COVERAGE_START_DATE_1 AS FINAL_COVERAGE_START_DATE,
                        COVERAGE_END_DATE_1 AS FINAL_COVERAGE_END_DATE,
                        CASE
                            WHEN COVERAGE_END_DATE_1 IS NULL
                            OR COVERAGE_END_DATE_1 = DATE '4000-12-31'
                            THEN TO_CHAR(
                                COALESCE(
                                    (SELECT TC.COVERAGE_END_DATE
                                     FROM MEMBER_USER.TAP_COVERAGE TC
                                     WHERE TC.COVERAGE_ID = BASE_DATA.COVERAGE_ID
                                     AND TC.COVERAGE_END_DATE IS NOT NULL
                                     AND TC.COVERAGE_END_DATE != DATE '4000-12-31'
                                     FETCH FIRST 1 ROW ONLY),
                                    (SELECT MAX(CT.EFFECTIVE_TO_DATE)
                                     FROM MEMBER_USER.TAP_COVERAGE_COVERED_THROUGH CT
                                     WHERE CT.COVERAGE_ID = BASE_DATA.COVERAGE_ID),
                                    TRUNC(SYSDATE)
                                ),
                                'YYYY-MM-DD'
                            )
                            ELSE TO_CHAR(COVERAGE_END_DATE_1, 'YYYY-MM-DD')
                        END AS FINAL_COVERAGE_END_DATE_LABEL,
                        GROSS_PREMIUM,
                        APTC,
                        STATE_SUBSIDY,
                        TRIBAL_SUBSIDY,
                        NET_PREMIUM
                    FROM BASE_DATA
                    GROUP BY
                        COVERAGE_ID,
                        COVERAGE_START_DATE_1,
                        COVERAGE_END_DATE_1,
                        GROSS_PREMIUM, APTC, STATE_SUBSIDY, TRIBAL_SUBSIDY, NET_PREMIUM
                ) 
                SELECT
                    COVERAGE_ID,
                    TO_CHAR(FINAL_COVERAGE_START_DATE, 'YYYY-MM-DD') AS FINAL_COVERAGE_START_DATE,
                    FINAL_COVERAGE_END_DATE_LABEL AS FINAL_COVERAGE_END_DATE,
                    GROSS_PREMIUM,
                    APTC,
                    STATE_SUBSIDY,
                    TRIBAL_SUBSIDY,
                    NET_PREMIUM
                FROM FINAL_DATES
                WHERE FINAL_COVERAGE_START_DATE < NVL(FINAL_COVERAGE_END_DATE, DATE '4000-12-31')
                ORDER BY FINAL_COVERAGE_START_DATE, FINAL_COVERAGE_END_DATE NULLS LAST
            """

            PREM_QUERY_INDOFF = """
            -- Premium history split by yearly premium change groups
           WITH MONTHLY_PREMIUM AS (
                               SELECT /*+ parallel(32) */
                                   REGEXP_SUBSTR(AN.ACCT_NBR, '[^-]+', 1, 1) AS RGN,
                                   REGEXP_SUBSTR(AN.ACCT_NBR, '[^-]+', 1, 2) AS GRP,
                                   P.PER_ID_NBR AS RMRN,
                                   M.MEMBERSHIP_ID,
                                   M.EXT_MEMBER_ID AS COVERAGE_ID,
                                   M.BO_STATUS_CD,
                                   POL.POLICY_NBR,
                                   AC.ACCT_ID,
                                   AC.CUST_CL_CD,
                                   AC.BILL_CYC_CD,
                                   EXTRACT(YEAR FROM BSG.START_DT) AS PREMIUM_YEAR,
                                   TRUNC(BSG.START_DT, 'MM') AS PREMIUM_MONTH,
                                   MIN(BSG.START_DT) AS PERIOD_START,
                                   MAX(BC.END_DT) AS PERIOD_END,
                                   SUM(
                                       CASE
                                           WHEN UPPER(BC.DESCR_ON_BILL) LIKE '%OFFSET%' THEN 0
                                           ELSE BSC.CALC_AMT
                                       END
                                   ) AS NET_PREMIUM,
                                   SUM(
                                       CASE
                                           WHEN UPPER(BC.DESCR_ON_BILL) LIKE 'STATE%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%OFFSET%' THEN BSC.CALC_AMT
                                           ELSE 0
                                       END
                                   ) AS STATE_SUBSIDY,
                                   SUM(
                                       CASE
                                           WHEN UPPER(BC.DESCR_ON_BILL) LIKE '%PREMIUM CREDIT%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%OFFSET%' THEN BSC.CALC_AMT
                                           ELSE 0
                                       END
                                   ) AS TRIBAL_SUBSIDY,
                                   SUM(
                                       CASE
                                           WHEN UPPER(BC.DESCR_ON_BILL) LIKE '%APTC%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%OFFSET%' THEN BSC.CALC_AMT
                                           ELSE 0
                                       END
                                   ) AS FEDERAL_SUBSIDY,
                                   SUM(
                                       CASE
                                           WHEN UPPER(BC.DESCR_ON_BILL) NOT LIKE '%STATE%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%APTC%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%PREMIUM CREDIT%'
                                               AND UPPER(BC.DESCR_ON_BILL) NOT LIKE '%OFFSET%' THEN BSC.CALC_AMT
                                           ELSE 0
                                       END
                                   ) AS GROSS_PREMIUM
                               FROM BILLING_OWNER.CI_MEMBERSHIP M
                               JOIN BILLING_OWNER.CI_MEMBERSHIP_PER MP
                                   ON MP.MEMBERSHIP_ID = M.MEMBERSHIP_ID
                                   AND MP.SA_REL_TYPE_CD IN ('SB', 'NCS')
                               JOIN BILLING_OWNER.CI_BILL_CHG_CHAR BCC
                                   ON BCC.SRCH_CHAR_VAL = M.MEMBERSHIP_ID
                                   AND BCC.CHAR_TYPE_CD = 'C1MMBRSH'
                               JOIN BILLING_OWNER.CI_BILL_CHG BC
                                   ON BC.BILLABLE_CHG_ID = BCC.BILLABLE_CHG_ID
                                   AND BC.BILLABLE_CHG_STAT = 10
                               JOIN BILLING_OWNER.CI_BSEG_CALC BSC
                                   ON BSC.BILLABLE_CHG_ID = BC.BILLABLE_CHG_ID
                               JOIN BILLING_OWNER.CI_BSEG BSG
                                   ON BSG.BSEG_ID = BSC.BSEG_ID
                                   AND BSG.BSEG_STAT_FLG = '50'
                                   AND BSG.START_DT >= DATE '2023-01-01'
                               JOIN BILLING_OWNER.CI_SA SA
                                   ON SA.SA_ID = BC.SA_ID
                               JOIN BILLING_OWNER.CI_ACCT AC
                                   ON AC.ACCT_ID = SA.ACCT_ID
                                   AND AC.CIS_DIVISION = 'IND'
                                   AND AC.CUST_CL_CD = 'INDOFF'
                               JOIN BILLING_OWNER.CI_ACCT_NBR AN
                                   ON AN.ACCT_ID = AC.ACCT_ID
                               JOIN BILLING_OWNER.CI_PER_ID P
                                   ON P.PER_ID = MP.PER_ID
                                   AND P.ID_TYPE_CD = 'RMRN'
                               JOIN BILLING_OWNER.CI_POLICY POL
                                   ON POL.POLICY_ID = M.POLICY_ID
                               WHERE P.PER_ID_NBR = :rmrn
                               GROUP BY
                                   REGEXP_SUBSTR(AN.ACCT_NBR, '[^-]+', 1, 1),
                                   REGEXP_SUBSTR(AN.ACCT_NBR, '[^-]+', 1, 2),
                                   P.PER_ID_NBR,
                                   M.MEMBERSHIP_ID,
                                   M.EXT_MEMBER_ID,
                                   M.BO_STATUS_CD,
                                   POL.POLICY_NBR,
                                   AC.ACCT_ID,
                                   AC.CUST_CL_CD,
                                   AC.BILL_CYC_CD,
                                   EXTRACT(YEAR FROM BSG.START_DT),
                                   TRUNC(BSG.START_DT, 'MM')
                           ),
                           CHANGE_FLAGS AS (
                               SELECT
                                   MP.*,
                                   CASE
                                       WHEN LAG(MP.NET_PREMIUM) OVER (
                                           PARTITION BY MP.RMRN, MP.MEMBERSHIP_ID, MP.PREMIUM_YEAR
                                           ORDER BY MP.PREMIUM_MONTH
                                       ) = MP.NET_PREMIUM THEN 0
                                       ELSE 1
                                   END AS PREMIUM_CHANGE_FLAG
                               FROM MONTHLY_PREMIUM MP
                           ),
                           CHANGE_GROUPS AS (
                               SELECT
                                   CF.*,
                                   SUM(CF.PREMIUM_CHANGE_FLAG) OVER (
                                       PARTITION BY CF.RMRN, CF.MEMBERSHIP_ID, CF.PREMIUM_YEAR
                                       ORDER BY CF.PREMIUM_MONTH
                                       ROWS UNBOUNDED PRECEDING
                                   ) AS PREMIUM_GROUP_ID
                               FROM CHANGE_FLAGS CF
                           )
                           SELECT
                               COVERAGE_ID,
                               GREATEST(MIN(PERIOD_START), PREMIUM_MONTH) AS FINAL_COVERAGE_START_DATE,
                               LEAST(MAX(PERIOD_END), LAST_DAY(PREMIUM_MONTH)) AS FINAL_COVERAGE_END_DATE,
                               GROSS_PREMIUM,
                               FEDERAL_SUBSIDY AS APTC,
                               STATE_SUBSIDY,
                               TRIBAL_SUBSIDY,
                               NET_PREMIUM
                           FROM CHANGE_GROUPS
                           GROUP BY
                               COVERAGE_ID,
                               PREMIUM_YEAR,
                               PREMIUM_MONTH,
                               PREMIUM_GROUP_ID,
                               NET_PREMIUM,
                               GROSS_PREMIUM,
                               FEDERAL_SUBSIDY,
                               STATE_SUBSIDY,
                               TRIBAL_SUBSIDY
                           ORDER BY
                               PREMIUM_YEAR,
                               PREMIUM_MONTH,
                               GREATEST(MIN(PERIOD_START), PREMIUM_MONTH)
            """

            ELGB_QUERY = """
                WITH MEMBER_COVERAGE AS (
                    SELECT DISTINCT 
                        TPM.REGION_PREFIXED_MRN,
                        TPC.PERSON_ID,
                        TPC.COVERAGE_ID,
                        TPC.PERSON_TERM_REASON_CODE,
                        TPC.PERSON_REL_TO_SUBSCRIBER_CODE,
                        TPC.PERSON_COVERED,
                        -- Keep the earliest start and latest end across all person-coverage
                        -- rows for this coverage to collapse mid-year amendments
                        MIN(TPC.EFFECTIVE_START_DATE) 
                            OVER (PARTITION BY TPM.REGION_PREFIXED_MRN, TPC.COVERAGE_ID) AS EFFECTIVE_START_DATE,
                        TPC.EFFECTIVE_DATE_CHANGE_REASON_CODE AS TPC_EFFECTIVE_DATE_CHANGE_REASON_CODE,
                        MAX(TPC.EFFECTIVE_END_DATE) 
                            OVER (PARTITION BY TPM.REGION_PREFIXED_MRN, TPC.COVERAGE_ID) AS EFFECTIVE_END_DATE
                    FROM MEMBER_USER.TAP_PERSON_MRN TPM
                    JOIN MEMBER_USER.TAP_PERSON_COVERAGE TPC
                        ON TPC.PERSON_ID = TPM.PERSON_ID
                    WHERE TPM.REGION_PREFIXED_MRN = :rmrn
                        AND TPM.RECORD_STATUS_CODE != 'D'
                        AND TPC.RECORD_STATUS_CODE != 'D'
                ),
                COVERAGE_DETAILS AS (
   select tc.coverage_id,
          tc.plan_group_id,
          tc.exchange_policy_id,
          tpgi.plan_group_name,
          tc.coverage_start_date,
          tc.coverage_end_date,
          ct.effective_to_date as covered_through_end_date,
          tc.coverage_enroll_reason_code,
          tc.coverage_effective_date_change_reason_code,
          tc.coverage_term_reason_code,
          tpgi.division_id,
          tpgi.eligibility_subgroup_id,
          tc.GROUP_SUBSCRIBER_ID
     from member_owner.tap_coverage tc
     join member_owner.tap_plan_group tpgi
   on tc.plan_group_id = tpgi.plan_group_id
     left join member_owner.tap_coverage_covered_through ct
   on ct.coverage_id = tc.coverage_id
     join (
      select distinct coverage_id
        from member_coverage
   ) mcf
   on mcf.coverage_id = tc.coverage_id
    where tc.record_status_code != 'D'
      and tpgi.record_status_code != 'D'),
                COVERAGE_MEMBERS AS (
                    SELECT 
                        SC.CVG_ID AS COVERAGE_ID,
                        MAX(DEP_AGG.PERSON_TERM_REASON_CODE) AS PERSON_TERM_REASON_CODE,
                        LISTAGG(DISTINCT TRIM(DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE)
                            || ':' || TRIM(DEP_AGG.REGION_PREFIXED_MRN)
                            || ':' || TRIM(DEP_AGG.FULL_NAME), ' | ') 
                            WITHIN GROUP (ORDER BY
                                CASE WHEN TRIM(DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE) = 'Self' THEN 0 ELSE 1 END,
                                DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE,
                                DEP_AGG.REGION_PREFIXED_MRN) AS MEMBERS,
                        LISTAGG(TRIM(DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE)
                            || ':' || TRIM(DEP_AGG.REGION_PREFIXED_MRN)
                            || ':' || TRIM(DEP_AGG.FULL_NAME)
                            || ':' || NVL(TO_CHAR(DEP_AGG.EFF_START, 'YYYY-MM-DD'), '')
                            || ':' || NVL(TO_CHAR(DEP_AGG.EFF_END, 'YYYY-MM-DD'), '')
                            || ':' || NVL(TRIM(DEP_AGG.PERSON_COVERED), ''), ' | ')
                            WITHIN GROUP (ORDER BY
                                CASE WHEN TRIM(DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE) = 'Self' THEN 0 ELSE 1 END,
                                DEP_AGG.PERSON_REL_TO_SUBSCRIBER_CODE,
                                DEP_AGG.REGION_PREFIXED_MRN,
                                DEP_AGG.EFF_START,
                                DEP_AGG.EFF_END) AS MEMBER_COVERAGE_DETAILS
                    FROM (
                        SELECT DISTINCT COVERAGE_ID AS CVG_ID
                        FROM MEMBER_COVERAGE
                    ) SC
                    JOIN (
                        -- Pre-collapse each person to one row per coverage:
                        -- earliest start date and latest end date across all their TPC rows
                        SELECT 
                            TPC_DEP.COVERAGE_ID AS DEP_COVERAGE_ID,
                            TPC_DEP.PERSON_ID AS PERSON_ID,
                            MAX(TPC_DEP.PERSON_TERM_REASON_CODE) AS PERSON_TERM_REASON_CODE,
                            MAX(TPC_DEP.PERSON_REL_TO_SUBSCRIBER_CODE) AS PERSON_REL_TO_SUBSCRIBER_CODE,
                            MAX(TPC_DEP.PERSON_COVERED) AS PERSON_COVERED,
                            MIN(TPC_DEP.EFFECTIVE_START_DATE) AS EFF_START,
                            MAX(TPC_DEP.EFFECTIVE_END_DATE) AS EFF_END,
                            MAX(TPM_DEP.REGION_PREFIXED_MRN) AS REGION_PREFIXED_MRN,
                            MAX(TP_DEP.FULL_NAME) AS FULL_NAME
                        FROM MEMBER_USER.TAP_PERSON_COVERAGE TPC_DEP
                        LEFT JOIN MEMBER_USER.TAP_PERSON_MRN TPM_DEP
                            ON TPM_DEP.PERSON_ID = TPC_DEP.PERSON_ID
                            AND TPM_DEP.RECORD_STATUS_CODE != 'D'
                        LEFT JOIN MEMBER_USER.TAP_PERSON TP_DEP
                            ON TP_DEP.PERSON_ID = TPC_DEP.PERSON_ID
                        WHERE TPC_DEP.COVERAGE_ID IN (
                            SELECT DISTINCT COVERAGE_ID
                            FROM MEMBER_COVERAGE
                        )
                        AND TPC_DEP.RECORD_STATUS_CODE != 'D'
                        AND TPM_DEP.REGION_CODE = TPC_DEP.REGION_CODE
                        GROUP BY TPC_DEP.COVERAGE_ID, TPC_DEP.PERSON_ID
                    ) DEP_AGG
                        ON DEP_AGG.DEP_COVERAGE_ID = SC.CVG_ID
                    GROUP BY SC.CVG_ID
                ),
                FILTERED_COVERAGE AS (
                    SELECT DISTINCT                         
                        MC.PERSON_REL_TO_SUBSCRIBER_CODE,
                        MC.PERSON_COVERED,
                        MC.EFFECTIVE_START_DATE AS COVERAGE_DEP_START_DATE,
                        MC.EFFECTIVE_END_DATE AS COVERAGE_DEP_END_DATE,
                        CD.COVERAGE_ID,
                        CD.PLAN_GROUP_ID,
                        CD.EXCHANGE_POLICY_ID,
                        CD.PLAN_GROUP_NAME,
                        CD.COVERAGE_START_DATE,
                        CD.COVERAGE_END_DATE,
                        CD.COVERAGE_ENROLL_REASON_CODE,
                        CD.COVERAGE_EFFECTIVE_DATE_CHANGE_REASON_CODE,
                        MC.TPC_EFFECTIVE_DATE_CHANGE_REASON_CODE,
                        COALESCE(CD.COVERAGE_TERM_REASON_CODE, MC.PERSON_TERM_REASON_CODE) AS COVERAGE_TERM_REASON_CODE,
                        CD.DIVISION_ID,
                        CD.ELIGIBILITY_SUBGROUP_ID,
                        COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) AS FINAL_COVERAGE_END_DATE,
                        CM.MEMBERS,
                        CM.MEMBER_COVERAGE_DETAILS,
                        CASE
                            -- 1. Person not covered (N/Q/X) → INACTIVE
                            WHEN MC.PERSON_COVERED IN ('N', 'Q', 'X') THEN 'Inactive'
                            -- 2. Past term date → INACTIVE
                            WHEN COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) IS NOT NULL
                                AND COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) < TRUNC(SYSDATE)
                                AND COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) != TO_DATE('4000-12-31','YYYY-MM-DD') 
                                THEN 'Inactive'
                            -- 3. Person pending (P) → PENDING ACTIVE
                            WHEN MC.PERSON_COVERED = 'P' THEN 'Pending Active'
                            -- 4. Person covered (Y) but future start → PENDING ACTIVE
                            WHEN MC.PERSON_COVERED = 'Y' AND CD.COVERAGE_START_DATE > TRUNC(SYSDATE) THEN 'Pending Active'
                            -- 5. Person covered (Y) and in coverage period → ACTIVE
                            WHEN MC.PERSON_COVERED = 'Y'
                                AND CD.COVERAGE_START_DATE <= TRUNC(SYSDATE)
                                AND (COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) IS NULL
                                    OR COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) = TO_DATE('4000-12-31','YYYY-MM-DD')
                                    OR COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) >= TRUNC(SYSDATE))
                                THEN 'Active'
                            -- 6. Default fallback
                            ELSE 'Unknown'
                        END AS PLAN_STATUS,
                        CD.GROUP_SUBSCRIBER_ID
                    FROM MEMBER_COVERAGE MC
                    LEFT JOIN COVERAGE_DETAILS CD
                        ON CD.COVERAGE_ID = MC.COVERAGE_ID
                    LEFT JOIN COVERAGE_MEMBERS CM
                        ON CM.COVERAGE_ID = MC.COVERAGE_ID
                    WHERE NOT (CD.COVERAGE_START_DATE > TRUNC(SYSDATE)
                        AND CD.COVERAGE_START_DATE = COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE))
                        AND (CD.COVERAGE_START_DATE >= TO_DATE('2023-01-01','YYYY-MM-DD')
                            OR COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) >= TO_DATE('2023-01-01','YYYY-MM-DD')
                            OR COALESCE(CD.COVERAGE_END_DATE, CD.COVERED_THROUGH_END_DATE, MC.EFFECTIVE_END_DATE) IS NULL)
                ),
                DUPLICATE_GROUPS AS (
                    SELECT 
                        COVERAGE_ID,
                        COVERAGE_START_DATE,
                        FINAL_COVERAGE_END_DATE,
                        COUNT(*) AS DUPLICATE_COUNT,
                        MAX(CASE 
                            WHEN TPC_EFFECTIVE_DATE_CHANGE_REASON_CODE IS NOT NULL THEN 1 
                            ELSE 0 
                        END) AS HAS_REASON_CODE
                    FROM FILTERED_COVERAGE
                    GROUP BY COVERAGE_ID, COVERAGE_START_DATE, FINAL_COVERAGE_END_DATE
                    HAVING COUNT(*) > 1
                ),
                DEDUPLICATED_COVERAGE AS (
                    SELECT FC.*
                    FROM FILTERED_COVERAGE FC
                    LEFT JOIN DUPLICATE_GROUPS DG
                        ON FC.COVERAGE_ID = DG.COVERAGE_ID
                        AND FC.COVERAGE_START_DATE = DG.COVERAGE_START_DATE
                        AND NVL(FC.FINAL_COVERAGE_END_DATE, TO_DATE('4000-12-31', 'YYYY-MM-DD')) 
                            = NVL(DG.FINAL_COVERAGE_END_DATE, TO_DATE('4000-12-31', 'YYYY-MM-DD'))
                    WHERE DG.COVERAGE_ID IS NULL
                        OR (DG.HAS_REASON_CODE = 1 AND FC.TPC_EFFECTIVE_DATE_CHANGE_REASON_CODE IS NOT NULL)
                        OR (DG.HAS_REASON_CODE = 0)
                )
                SELECT *
                FROM DEDUPLICATED_COVERAGE
                ORDER BY
                    CASE PLAN_STATUS
                        WHEN 'Active' THEN 0
                        WHEN 'Pending Active' THEN 1
                        WHEN 'Inactive' THEN 2
                        ELSE 3
                    END,
                    COVERAGE_START_DATE DESC,
                    FINAL_COVERAGE_END_DATE DESC
            """

            FS_CAOFF_MBR_QUERY = """
                SELECT 
                    ALL_PLANS.FK_ENRU_PURCH_IK       AS PLAN_GROUP_ID,
                    ALL_PLANS.FK_ENRU_ENRL_NB        AS ELIGIBILITY_SUBGROUP_ID,
                    ALL_PLANS.DA_PRSN_MRN_ID         AS MEMBER_MRN,
                    ALL_PLANS.DA_PRSN_MRN_PFX_ID     AS MEMBER_MRN_PFX,
                    ALL_PLANS.DA_MBAR_CUR_AR_CD       AS PERSON_REL_TO_SUBSCRIBER_CODE,
                    ALL_PLANS.DA_MBIT_CUR_FR_NM       AS FIRST_NAME,
                    ALL_PLANS.DA_MBIT_CUR_MD_NM       AS MIDDLE_NAME,
                    ALL_PLANS.DA_MBIT_CUR_LT_NM       AS LAST_NAME,
                    ALL_PLANS.DA_MBST_CUR_CST_DT      AS COVERAGE_START_DATE,
                    ALL_PLANS.DA_MBST_CUR_CSO_DT      AS COVERAGE_END_DATE,
                    ALL_PLANS.DA_MBST_CUR_STS_CD      AS COVERAGE_STATUS,
                    ALL_PLANS.FK_CNOP_CNT_OPT_IK,
                    ALL_PLANS.CURR_NM                 AS PLAN_GROUP_NAME,
                    ALL_PLANS.BNFT_PLAN_IK            AS BENEFIT_PLAN_ID,
                    ALL_PLANS.BNFT_PLAN_DS            AS BENEFIT_PLAN_DESCRIPTION,                    
                    CASE 
                        WHEN ALL_PLANS.DA_MBST_CUR_STS_CD = 'ACTIVE' 
                        AND (ALL_PLANS.DA_MBST_CUR_CSO_DT = DATE '4000-12-31' OR ALL_PLANS.DA_MBST_CUR_CSO_DT IS NULL)                        
                        THEN NULL 
                        ELSE ALL_PLANS.TERM_REASON
                    END AS COVERAGE_TERM_REASON_CODE,
                    CASE
                        WHEN ALL_PLANS.DA_MBST_CUR_CST_DT > TRUNC(SYSDATE)
                            THEN 'Pending Active'
                        WHEN ALL_PLANS.DA_MBST_CUR_CST_DT <= TRUNC(SYSDATE)
                            AND ALL_PLANS.DA_MBST_CUR_CSO_DT IS NOT NULL
                            AND ALL_PLANS.DA_MBST_CUR_CSO_DT < TRUNC(SYSDATE)
                            THEN 'Inactive'
                        WHEN ALL_PLANS.DA_MBST_CUR_CST_DT <= TRUNC(SYSDATE)
                            AND (ALL_PLANS.DA_MBST_CUR_CSO_DT IS NULL
                                    OR ALL_PLANS.DA_MBST_CUR_CSO_DT >= TRUNC(SYSDATE))
                            THEN 'Active'
                        ELSE 'Unknown'
                    END AS PLAN_STATUS
                FROM                                                                            
                (                                                                           
                SELECT MBSH.SCB_PER_IK,                                                       
                        MBSH.SCB_SEQ_NB,
                        MBSH.DA_MBST_CUR_CSO_DT,
                        -- MBSH.DA_MBAR_ENR_RSN_CD                                                       
                        MBSH.DA_MBAR_TER_RSN_CD                                                       
                FROM KPMC_DH_FS_OWNER.TMBSH_MEMBERSHIP MBSH                                              
                WHERE MBSH.DA_PRSN_MRN_ID     = :fs_mrn                                     
                    AND MBSH.DA_PRSN_MRN_PFX_ID = :partition_id                                        
                    and MBSH.FK_ENRU_PURCH_IK   IN (500111,800160,800111,500100,500101,500150,500160,500200,500201,500300,800100,800101,800150,800200,800202,800201,800300,38132)                              
                    AND (MBSH.DA_MBST_CUR_CSO_DT >= MBSH.DA_MBST_CUR_CST_DT
                        OR MBSH.DA_MBST_CUR_CSO_DT IS NULL
                        OR MBSH.DA_MBAR_CUR_AR_CD  = 'NON-COV SUB')
                ) SUB                                                                         
                INNER JOIN                                                                    
                (                                                                             
                SELECT MBSH.FK_ENRU_PURCH_IK,                                                 
                        MBSH.FK_ENRU_ENRL_NB,                                                  
                        MBSH.SCB_PER_IK,                                                       
                        MBSH.SCB_SEQ_NB,                                                       
                        MBSH.DA_PRSN_MRN_ID,                                                   
                        MBSH.DA_PRSN_MRN_PFX_ID,                                               
                        MBSH.DA_MBST_CUR_STS_CD,                                               
                        MBSH.DA_MBST_CUR_CST_DT,                                               
                        MBSH.DA_MBST_CUR_CSO_DT,                                               
                        MBSH.DA_MBAR_CUR_AR_CD,                                                
                        MBSH.DA_MBIT_CUR_FR_NM,                                                
                        MBSH.DA_MBIT_CUR_MD_NM,                                                
                        MBSH.DA_MBIT_CUR_LT_NM,                                                
                        MBCO.FK_CNOP_CNT_OPT_IK,                                               
                        CNOP.CURR_NM,                                                  
                        BPLN.BNFT_PLAN_IK,                                                     
                        BPLN.BNFT_PLAN_DS,
                        -- MBSH.DA_MBAR_ENR_RSN_CD  AS TERM_REASON                                                      
                        -- MBSH.DA_MBAR_TER_RSN_CD  AS TERM_REASON
                        -- Use the subscriber termination reason across the enrollment group; if no subscriber row exists, fall back to that row's own termination reason.
                        NVL(
                            MAX(CASE
                                    WHEN MBSH.DA_MBAR_CUR_AR_CD = 'SUBSCRIBER' THEN MBSH.DA_MBAR_TER_RSN_CD
                                END) OVER (
                                    PARTITION BY MBSH.SCB_PER_IK,
                                                MBSH.SCB_SEQ_NB,
                                                MBSH.FK_ENRU_PURCH_IK,
                                                MBSH.FK_ENRU_ENRL_NB
                                ),
                            MBSH.DA_MBAR_TER_RSN_CD
                        ) AS TERM_REASON
                    FROM KPMC_DH_FS_OWNER.TMBSH_MEMBERSHIP MBSH,                                           
                        KPMC_DH_FS_OWNER.TMBCO_MBSH_CNTR_OP MBCO,                                         
                        KPMC_DH_FS_OWNER.TCNOP_CNTR_OPTN CNOP,                                            
                        KPMC_DH_FS_OWNER.TBPLN_BNFT_PLAN BPLN                                             
                    WHERE MBSH.FK_ENRU_PURCH_IK   = MBCO.FK_MBSH_PURCH_IK                       
                    AND MBSH.FK_ENRU_ENRL_NB    = MBCO.FK_MBSH_ENRL_NB                        
                    AND (MBSH.DA_MBST_CUR_CSO_DT >= MBSH.DA_MBST_CUR_CST_DT
                        OR MBSH.DA_MBST_CUR_CSO_DT IS NULL)
                    AND MBSH.SCB_PER_IK         = MBCO.FK_MBSH_SCB_PER_IK                     
                    AND MBSH.SCB_SEQ_NB         = MBCO.FK_MBSH_SCB_SEQ_NB                     
                    AND MBSH.FK_PRSN_PRSN_IK    = MBCO.FK_MBSH_PRSN_IK                        
                    AND MBSH.SEQ_NB             = MBCO.FK_MBSH_MBSHSEQ_NB                     
                    AND MBCO.DA_MBCS_CR_CVSO_DT > MBCO.DA_MBCS_CR_CVST_DT                     
                    AND MBCO.FK_CNOP_CNT_OPT_IK = CNOP.CNTR_OPTN_IK                           
                    AND CNOP.FK_BPLN_PLAN_IK    = BPLN.BNFT_PLAN_IK       
                    AND (MBSH.DA_MBST_CUR_CST_DT >= DATE '2023-01-01'
                        OR ( MBSH.DA_MBST_CUR_CSO_DT >= DATE '2023-01-01'
                                OR MBSH.DA_MBST_CUR_CSO_DT IS NULL )
                    )
                    ) ALL_PLANS                                                                      
                    ON  SUB.SCB_PER_IK         = ALL_PLANS.SCB_PER_IK                                 
                    AND SUB.SCB_SEQ_NB         = ALL_PLANS.SCB_SEQ_NB
                ORDER BY
                    CASE PLAN_STATUS
                        WHEN 'Active'         THEN 0
                        WHEN 'Pending Active' THEN 1
                        WHEN 'Inactive'       THEN 2
                        ELSE 3
                    END,
                    COVERAGE_START_DATE DESC,
                    COVERAGE_END_DATE DESC                                                                
            """                                                                 

            CURRENT_BALANCE_QUERY = """
                /* Regular Invoice Details */
                SELECT 
                    (SELECT SUM(A.CUR_AMT) FROM CISADM.CI_FT A, CISADM.CI_SA B WHERE A.SA_ID=B.SA_ID AND B.ACCT_ID=BL.ACCT_ID) CURRENT_BALANCE
                    FROM
                        /** Get original and unpaid amounts by bill, currency (BLCRAMT) **/
                        (
                        SELECT BLCRME.BILL_ID , BLCRME.CURRENCY_CD ,
                            SUM(BLCRME.ORIG_AMT)   AS INV_TRANS_AMT ,
                            SUM(BLCRME.UNPAID_AMT) AS UNPAID_AMT
                        FROM
                            /** Get FT amounts by bill, currency, match event (BLCRME) **/
                            (
                            SELECT FT.BILL_ID ,FT.CURRENCY_CD ,FT.MATCH_EVT_ID,
                            /** If no match event, unpaid is orig amount **/
                            /** If match event balanced, unpaid is 0 **/
                            /** Else unpaid is ft total for match event **/
                            CASE
                                WHEN FT.MATCH_EVT_ID = ' '
                                THEN SUM(FT.CUR_AMT)
                                WHEN (SELECT MEVT.MEVT_STATUS_FLG
                                FROM CISADM.CI_MATCH_EVT MEVT
                                WHERE MEVT.MATCH_EVT_ID = FT.MATCH_EVT_ID) = 'B'
                                THEN 0
                                ELSE
                                (SELECT SUM(FT2.CUR_AMT)
                                    FROM CISADM.CI_FT FT2
                                    WHERE FT2.MATCH_EVT_ID = FT.MATCH_EVT_ID
                                    AND FT2.FREEZE_SW      = 'Y'
                                    AND FT2.CURRENCY_CD    = FT.CURRENCY_CD
                                )
                                END  AS UNPAID_AMT ,
                                SUM(FT.CUR_AMT) AS ORIG_AMT
                            FROM CISADM.CI_FT FT
                            WHERE FT.SA_ID IN (SELECT SA_ID FROM CISADM.CI_SA WHERE ACCT_ID =:acct_id)
                            AND FT.FREEZE_SW    = 'Y'
                            AND FT.FT_TYPE_FLG IN ('BS','BX','AD','AX')
                            GROUP BY FT.BILL_ID,FT.CURRENCY_CD,FT.MATCH_EVT_ID
                            ) BLCRME
                        GROUP BY BLCRME.BILL_ID,BLCRME.CURRENCY_CD
                        ) BLCRAMT,
                        CISADM.CI_BILL BL ,
                        CISADM.CI_ACCT_PER AP,
                        CISADM.CI_PER PER,
                        /* Address Changes*/
                        CISADM.C1_ADDRESS ADR, CISADM.C1_ADDRESS_ENTITY ADRENT,
                        /* Address Changes*/
                        CISADM.CI_PER_ID PID,
                        CISADM.CI_PER_NAME PN,
                        CISADM.CI_PER_ADDR_OVRD AO
                        WHERE BL.ACCT_ID    = AP.ACCT_ID
                        AND AP.MAIN_CUST_SW = 'Y'
                        AND ADR.ADDR_STATUS_FLG (+)='C1AC'
                        AND AP.PER_ID       = PER.PER_ID
                        AND PER.PER_ID      = PID.PER_ID
                        AND AO.ACCT_ID(+)   = AP.ACCT_ID
                        AND AO.PER_ID(+)    = AP.PER_ID
                        AND PID.PRIM_SW     = 'Y'
                        AND PID.PER_ID      = PN.PER_ID
                        AND PN.PRIM_NAME_SW = 'Y'
                        AND BL.ACCT_ID      = :acct_id
                        AND BL.BILL_ID      = BLCRAMT.BILL_ID
                        AND BL.GRP_REF_VAL NOT IN (SELECT INVOICE_REQ_ID from CISADM.C1_INVOICE_REQ)
                        /* Address Changes*/
                        and PER.PER_ID = adrent.entity_id(+)
                        and adrent.address_id = adr.address_id(+)
                        and adrent.address_type_flg(+) = 'MAIN' 
                        and ( adrent.efft_dt is null or adrent.efft_dt = (select max(efft_dt) from CISADM.C1_ADDRESS_ENTITY adrent1
                        where adrent1.efft_dt(+) <= CURRENT_DATE and adrent1.entity_id(+) = PER.PER_ID 
                        and adrent1.address_type_flg(+) ='MAIN' and adrent1.entity_flg(+) ='PERS'))
                        FETCH FIRST 1 ROW ONLY
                        /*Address Changes*/
                """

            INV_QUERY = """
                WITH ACCOUNT_NUMBER_BUILD AS (
                    SELECT 
                        TC.COVERAGE_ID,
                        TPM.REGION_CODE,
                        TPM.REGION_CODE || '-' || TPGI.REGIONAL_CUSTOMER_ID || '-' || TPGI.ELIGIBILITY_SUBGROUP_ID || '-' || TPM.ID_VALUE AS ACCOUNT_NUMBER,
                        TPM.REGION_PREFIXED_MRN
                    FROM MEMBER_USER.TAP_PERSON_MRN TPM 
                    INNER JOIN MEMBER_USER.TAP_PERSON_COVERAGE TPC 
                        ON TPC.PERSON_ID = TPM.PERSON_ID
                    INNER JOIN MEMBER_USER.TAP_COVERAGE TC 
                        ON TC.COVERAGE_ID = TPC.COVERAGE_ID
                    INNER JOIN MEMBER_USER.TAP_PLAN_GROUP TPGI 
                        ON TC.PLAN_GROUP_ID = TPGI.PLAN_GROUP_ID
                    WHERE TPM.REGION_PREFIXED_MRN = :rmrn
                ),

                -- Generate all suffix numbers (0-20)
                SUFFIX_GENERATOR AS (
                    SELECT LEVEL - 1 AS SUFFIX_NUM 
                    FROM DUAL 
                    CONNECT BY LEVEL <= 51
                ),

                -- Find ALL consecutive suffixes that exist (0 to N where N+1 doesn't exist)
                MAX_SUFFIX_FOUND AS (
                    SELECT 
                        ANB.ACCOUNT_NUMBER,
                        MAX(
                            CASE 
                                WHEN EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN
                                    WHERE CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                                )
                                AND NOT EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN2
                                    WHERE CAN2.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM + 1, 0, '', '-' || (SG.SUFFIX_NUM + 1))
                                )
                                THEN SG.SUFFIX_NUM
                            END
                        ) AS MAX_SUFFIX
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    WHERE SG.SUFFIX_NUM <= 50
                    GROUP BY ANB.ACCOUNT_NUMBER
                ),

                -- DYNAMIC CASCADING: Get all suffixes from 0 to MAX_SUFFIX
                ACCT_ID_LOOKUP_RAW AS (
                    SELECT 
                        ANB.COVERAGE_ID,
                        ANB.ACCOUNT_NUMBER,
                        CAN.ACCT_ID,
                        CAN.ACCT_NBR AS ACTUAL_ACCT_NBR,
                        ANB.REGION_CODE,
                        ANB.REGION_PREFIXED_MRN,
                        CAP.PER_ID,
                        CA.CUST_CL_CD AS CC_CL_CD,
                        SG.SUFFIX_NUM AS PRIORITY
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    INNER JOIN MAX_SUFFIX_FOUND MSF
                        ON ANB.ACCOUNT_NUMBER = MSF.ACCOUNT_NUMBER
                        AND SG.SUFFIX_NUM <= MSF.MAX_SUFFIX
                    INNER JOIN BILLING_OWNER.CI_ACCT_NBR CAN
                        ON CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                    INNER JOIN BILLING_OWNER.CI_ACCT_PER CAP
                        ON CAN.ACCT_ID = CAP.ACCT_ID
                    INNER JOIN BILLING_OWNER.CI_ACCT CA
                        ON CAN.ACCT_ID = CA.ACCT_ID
                ),

                -- Deduplicate if needed
                ACCT_ID_LOOKUP AS (
                    SELECT DISTINCT * FROM ACCT_ID_LOOKUP_RAW
                ),

                CI_FT_AGG AS (
                    SELECT
                        FT.BILL_ID,
                        CB.DUE_DT,
                        CB.BILL_DT,
                        AIL.ACCT_ID AS BILLING_ACCT_ID,
                        AIL.REGION_CODE,  
                        AIL.COVERAGE_ID,  
                        AIL.CC_CL_CD,   
                        CASE
                            WHEN SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS', 'AD') THEN 1 ELSE 0 END) > 0 THEN 'BS'
                            ELSE 'BX'
                        END AS FT_TYPE_FLG,
                        SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS','BX') THEN FT.CUR_AMT ELSE 0 END) AS SUM_CUR_AMT,
                        SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS','BX','AD','AX') THEN FT.TOT_AMT ELSE 0 END) AS SUM_TOT_AMT
                    FROM BILLING_OWNER.CI_FT FT
                    INNER JOIN BILLING_OWNER.CI_BILL CB
                        ON FT.BILL_ID = CB.BILL_ID
                    INNER JOIN ACCT_ID_LOOKUP AIL
                        ON CB.ACCT_ID = AIL.ACCT_ID
                    WHERE FT.FT_TYPE_FLG IN ('BS','BX','AD','AX')
                    GROUP BY
                        FT.BILL_ID,
                        CB.DUE_DT,
                        CB.BILL_DT,
                        AIL.ACCT_ID,
                        AIL.REGION_CODE,
                        AIL.COVERAGE_ID,
                        AIL.CC_CL_CD
                )

                SELECT
                    CI_FT_AGG.BILLING_ACCT_ID,
                    CI_FT_AGG.DUE_DT,
                    CI_FT_AGG.BILL_ID,
                    CI_FT_AGG.CC_CL_CD AS MEMBERSHIP_LINE_OF_BUSINESS,  
                    CI_FT_AGG.FT_TYPE_FLG AS INVOICE_STATUS,
                    CI_FT_AGG.BILL_DT AS TRANSACTION_DT,
                    COALESCE(CI_FT_AGG.SUM_CUR_AMT, 0) AS TRANSACTION_AMOUNT,
                    COALESCE(CI_FT_AGG.SUM_TOT_AMT, 0) AS TRANSACTION_AMOUNT_TOT
                FROM CI_FT_AGG
                LEFT JOIN MEMBER_USER.TAP_COVERAGE_PREMIUM_RATE TCPR
                    ON TCPR.COVERAGE_ID = CI_FT_AGG.COVERAGE_ID 
                WHERE CI_FT_AGG.FT_TYPE_FLG IN ('BS', 'BX')
                GROUP BY
                    CI_FT_AGG.BILLING_ACCT_ID,
                    CI_FT_AGG.DUE_DT,
                    CI_FT_AGG.BILL_ID,
                    CI_FT_AGG.CC_CL_CD,
                    CI_FT_AGG.FT_TYPE_FLG,
                    CI_FT_AGG.BILL_DT,
                    CI_FT_AGG.SUM_CUR_AMT,
                    CI_FT_AGG.SUM_TOT_AMT,
                    CI_FT_AGG.REGION_CODE
                ORDER BY
                    CI_FT_AGG.BILLING_ACCT_ID,
                    CI_FT_AGG.DUE_DT DESC,
                    CI_FT_AGG.BILL_ID
            """

            INV_QUERY_INDOFF = """
                WITH MEM_DATA AS (
                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_SUB_MRN = :rmrn
                    AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')
                    UNION ALL
                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_MEM_MRN = :rmrn
                        AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')
                    AND NOT EXISTS (
                            SELECT 1
                            FROM BILLING_OWNER.CM_FME_DATA
                            WHERE CM_SUB_MRN = :rmrn
                            AND CUST_CL_CD IN ('INDOFF', 'INDON')
                            )
                    ),
                    CI_FT_AGG AS (
                        SELECT
                            FT.BILL_ID,
                            CB.DUE_DT,
                            CB.BILL_DT,
                            MD.BILLING_ACCT_ID,
                            MD.CUST_CL_CD,
                            MD.CM_REGION,
                            MD.CM_MEM_MRN,
                            CASE
                                WHEN SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS', 'AD') THEN 1 ELSE 0 END) > 0 THEN 'BS'
                                ELSE 'BX'
                            END AS FT_TYPE_FLG,
                            SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS','BX') THEN FT.CUR_AMT ELSE 0 END) AS SUM_CUR_AMT,
                            SUM(CASE WHEN FT.FT_TYPE_FLG IN ('BS','BX','AD','AX') THEN FT.TOT_AMT ELSE 0 END) AS SUM_TOT_AMT
                        FROM BILLING_OWNER.CI_FT FT
                        INNER JOIN BILLING_OWNER.CI_BILL CB
                            ON FT.BILL_ID = CB.BILL_ID
                        INNER JOIN MEM_DATA MD
                            ON CB.ACCT_ID = MD.BILLING_ACCT_ID
                        WHERE FT.FT_TYPE_FLG IN ('BS','BX','AD','AX')
                        GROUP BY
                            FT.BILL_ID,
                            CB.DUE_DT,
                            CB.BILL_DT,
                            MD.BILLING_ACCT_ID,
                            MD.CUST_CL_CD,
                            MD.CM_REGION,
                            MD.CM_MEM_MRN
                    )
                    SELECT
                        CI_FT_AGG.BILLING_ACCT_ID,
                        CI_FT_AGG.DUE_DT,
                        CI_FT_AGG.BILL_ID,
                        CI_FT_AGG.CUST_CL_CD AS MEMBERSHIP_LINE_OF_BUSINESS,
                        CI_FT_AGG.FT_TYPE_FLG AS INVOICE_STATUS,
                        CI_FT_AGG.BILL_DT AS TRANSACTION_DT,
                        COALESCE(CI_FT_AGG.SUM_CUR_AMT, 0) AS TRANSACTION_AMOUNT,
                        COALESCE(CI_FT_AGG.SUM_TOT_AMT, 0) AS TRANSACTION_AMOUNT_TOT
                    FROM CI_FT_AGG
                    WHERE CI_FT_AGG.FT_TYPE_FLG IN ('BS', 'BX')
                    GROUP BY
                        CI_FT_AGG.BILLING_ACCT_ID,
                        CI_FT_AGG.DUE_DT,
                        CI_FT_AGG.BILL_ID,
                        CI_FT_AGG.CUST_CL_CD,
                        CI_FT_AGG.FT_TYPE_FLG,
                        CI_FT_AGG.BILL_DT,
                        CI_FT_AGG.SUM_CUR_AMT,
                        CI_FT_AGG.SUM_TOT_AMT,
                        CI_FT_AGG.CM_REGION
                    ORDER BY
                        CI_FT_AGG.BILLING_ACCT_ID,
                        CI_FT_AGG.DUE_DT DESC,
                        CI_FT_AGG.BILL_ID
            """

            PAYMNT_ADJ_QUERY = """
                WITH ACCOUNT_NUMBER_BUILD AS (
                    SELECT 
                        TPM.REGION_CODE || '-' || TPGI.REGIONAL_CUSTOMER_ID || '-' || TPGI.ELIGIBILITY_SUBGROUP_ID || '-' || TPM.ID_VALUE AS ACCOUNT_NUMBER,
                        TPM.REGION_PREFIXED_MRN
                    FROM MEMBER_USER.TAP_PERSON_MRN TPM 
                    INNER JOIN MEMBER_USER.TAP_PERSON_COVERAGE TPC 
                        ON TPC.PERSON_ID = TPM.PERSON_ID
                    INNER JOIN MEMBER_USER.TAP_COVERAGE TC 
                        ON TC.COVERAGE_ID = TPC.COVERAGE_ID
                    INNER JOIN MEMBER_USER.TAP_PLAN_GROUP TPGI 
                        ON TC.PLAN_GROUP_ID = TPGI.PLAN_GROUP_ID
                    WHERE TPM.REGION_PREFIXED_MRN = :rmrn
                ),

                SUFFIX_GENERATOR AS (
                    SELECT LEVEL - 1 AS SUFFIX_NUM 
                    FROM DUAL 
                    CONNECT BY LEVEL <= 51
                ),

                -- Fixed: Find max consecutive suffix without complex HAVING
                MAX_SUFFIX_FOUND AS (
                    SELECT 
                        ANB.ACCOUNT_NUMBER,
                        MAX(
                            CASE 
                                WHEN EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN
                                    WHERE CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                                )
                                AND NOT EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN2
                                    WHERE CAN2.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM + 1, 0, '', '-' || (SG.SUFFIX_NUM + 1))
                                )
                                THEN SG.SUFFIX_NUM
                            END
                        ) AS MAX_SUFFIX
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    WHERE SG.SUFFIX_NUM <= 50
                    GROUP BY ANB.ACCOUNT_NUMBER
                ),

                ACCT_ID_LOOKUP AS (
                    SELECT DISTINCT
                        CAN.ACCT_NBR AS ACTUAL_ACCT_NBR,
                        CAN.ACCT_ID
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    INNER JOIN MAX_SUFFIX_FOUND MSF
                        ON ANB.ACCOUNT_NUMBER = MSF.ACCOUNT_NUMBER
                        AND SG.SUFFIX_NUM <= MSF.MAX_SUFFIX
                    INNER JOIN BILLING_OWNER.CI_ACCT_NBR CAN
                        ON CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                )

                SELECT DISTINCT
                    CAST(AIL.ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    CPT.PAY_TENDER_ID,
                    CP.PAY_ID AS TRANSACTION_ID,
                    -1 * CP.PAY_AMT AS AMOUNT,
                    CP.CAN_RSN_CD AS CANCEL_REASON,
                    CP.MATCH_TYPE_CD,
                    CPT.CURRENCY_CD AS CURRENCY,
                    CPE.PAY_DT AS TRANSACTION_DATE,
                    CPT.TENDER_TYPE_CD,
                    'PAYMENT' AS TRANS_TYPE,
                    CP.ACTUAL_UPDATE_TIMESTAMP AS TRANSACTION_DATE_TIME
                FROM ACCT_ID_LOOKUP AIL
                INNER JOIN BILLING_OWNER.CI_PAY CP 
                    ON CP.ACCT_ID = AIL.ACCT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_EVENT CPE
                    ON CP.PAY_EVENT_ID = CPE.PAY_EVENT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_TNDR CPT 
                    ON CP.PAY_EVENT_ID = CPT.PAY_EVENT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_SEG CPS
                    ON CPS.PAY_ID = CP.PAY_ID

                UNION ALL

                SELECT DISTINCT
                    CAST(AIL.ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    REFDTLS.ADJ_ID AS PAY_TENDER_ID,
                    REFDTLS.ENTITY_ID AS TRANSACTION_ID,
                    REFDTLS.REF_WO_AMT AS AMOUNT,
                    NULL AS CANCEL_REASON,
                    NULL AS MATCH_TYPE_CD,
                    REFDTLS.CURRENCY_CD AS CURRENCY,
                    REFCHAR.EFFDT AS TRANSACTION_DATE,
                    NULL AS TENDER_TYPE_CD,
                    REFCHAR.CHAR_VAL AS TRANS_TYPE,
                    ADJ.ACTUAL_UPDATE_TIMESTAMP AS TRANSACTION_DATE_TIME
                FROM ACCT_ID_LOOKUP AIL
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ CREF
                    ON AIL.ACCT_ID = CREF.ACCT_ID
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ_DTLS REFDTLS
                    ON CREF.REF_WO_REQ_ID = REFDTLS.REF_WO_REQ_ID
                INNER JOIN BILLING_OWNER.CI_ADJ ADJ
                    ON ADJ.ADJ_ID = REFDTLS.ADJ_ID
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ_CHAR REFCHAR
                    ON REFDTLS.REF_WO_REQ_ID = REFCHAR.REF_WO_REQ_ID
                INNER JOIN BILLING_OWNER.CI_ADJ_APREQ APREQ 
                    ON ADJ.ADJ_ID = APREQ.ADJ_ID

                ORDER BY TRANSACTION_DATE ASC
            """

            PAYMNT_ADJ_QUERY_INDOFF = """
                WITH MEM_DATA AS (
                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_SUB_MRN = :rmrn
                    AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')

                    UNION ALL

                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_MEM_MRN = :rmrn
                        AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')
                    AND NOT EXISTS (
                            SELECT 1
                            FROM BILLING_OWNER.CM_FME_DATA
                            WHERE CM_SUB_MRN = :rmrn
                            AND CUST_CL_CD IN ('INDOFF', 'INDON')
                        )
                )

                -- Combine Payments and Refunds
                SELECT DISTINCT
                    CAST(MD.BILLING_ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    CPT.PAY_TENDER_ID,
                    CP.PAY_ID AS TRANSACTION_ID,
                    -1 * CP.PAY_AMT AS AMOUNT,
                    CP.CAN_RSN_CD AS CANCEL_REASON,
                    CP.MATCH_TYPE_CD,
                    CPT.CURRENCY_CD AS CURRENCY,
                    CPE.PAY_DT AS TRANSACTION_DATE,
                    CPT.TENDER_TYPE_CD,
                    'PAYMENT' AS TRANS_TYPE,
                    CP.ACTUAL_UPDATE_TIMESTAMP AS TRANSACTION_DATE_TIME
                FROM MEM_DATA MD
                INNER JOIN BILLING_OWNER.CI_PAY CP 
                    ON CP.ACCT_ID = MD.BILLING_ACCT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_EVENT CPE
                    ON CP.PAY_EVENT_ID = CPE.PAY_EVENT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_TNDR CPT 
                    ON CP.PAY_EVENT_ID = CPT.PAY_EVENT_ID
                INNER JOIN BILLING_OWNER.CI_PAY_SEG CPS
                    ON CPS.PAY_ID = CP.PAY_ID

                UNION ALL

                SELECT DISTINCT
                    CAST(MD.BILLING_ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    REFDTLS.ADJ_ID AS PAY_TENDER_ID,
                    REFDTLS.ENTITY_ID AS TRANSACTION_ID,
                    REFDTLS.REF_WO_AMT AS AMOUNT,
                    NULL AS CANCEL_REASON,
                    NULL AS MATCH_TYPE_CD,
                    REFDTLS.CURRENCY_CD AS CURRENCY,
                    REFCHAR.EFFDT AS TRANSACTION_DATE,
                    NULL AS TENDER_TYPE_CD,
                    REFCHAR.CHAR_VAL AS TRANS_TYPE,
                    ADJ.ACTUAL_UPDATE_TIMESTAMP AS TRANSACTION_DATE_TIME
                FROM MEM_DATA MD
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ CREF
                    ON MD.BILLING_ACCT_ID = CREF.ACCT_ID
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ_DTLS REFDTLS
                    ON CREF.REF_WO_REQ_ID = REFDTLS.REF_WO_REQ_ID
                INNER JOIN BILLING_OWNER.CI_ADJ ADJ
                    ON ADJ.ADJ_ID = REFDTLS.ADJ_ID
                INNER JOIN BILLING_OWNER.C1_REF_WO_REQ_CHAR REFCHAR
                    ON REFDTLS.REF_WO_REQ_ID = REFCHAR.REF_WO_REQ_ID
                INNER JOIN BILLING_OWNER.CI_ADJ_APREQ APREQ 
                    ON ADJ.ADJ_ID = APREQ.ADJ_ID

                ORDER BY TRANSACTION_DATE ASC

            """

            ADJ_QUERY = """
                WITH ACCOUNT_NUMBER_BUILD AS (
                    SELECT 
                        TPM.REGION_CODE || '-' || TPGI.REGIONAL_CUSTOMER_ID || '-' || TPGI.ELIGIBILITY_SUBGROUP_ID || '-' || TPM.ID_VALUE AS ACCOUNT_NUMBER,
                        TPM.REGION_PREFIXED_MRN
                    FROM MEMBER_USER.TAP_PERSON_MRN TPM 
                    INNER JOIN MEMBER_USER.TAP_PERSON_COVERAGE TPC 
                        ON TPC.PERSON_ID = TPM.PERSON_ID
                    INNER JOIN MEMBER_USER.TAP_COVERAGE TC 
                        ON TC.COVERAGE_ID = TPC.COVERAGE_ID
                    INNER JOIN MEMBER_USER.TAP_PLAN_GROUP TPGI 
                        ON TC.PLAN_GROUP_ID = TPGI.PLAN_GROUP_ID
                    WHERE TPM.REGION_PREFIXED_MRN = :rmrn
                ),

                SUFFIX_GENERATOR AS (
                    SELECT LEVEL - 1 AS SUFFIX_NUM 
                    FROM DUAL 
                    CONNECT BY LEVEL <= 51
                ),

                -- Find max consecutive suffix (stops at first missing)
                MAX_SUFFIX_FOUND AS (
                    SELECT 
                        ANB.ACCOUNT_NUMBER,
                        MAX(
                            CASE 
                                WHEN EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN
                                    WHERE CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                                )
                                AND NOT EXISTS (
                                    SELECT 1 FROM BILLING_OWNER.CI_ACCT_NBR CAN2
                                    WHERE CAN2.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM + 1, 0, '', '-' || (SG.SUFFIX_NUM + 1))
                                )
                                THEN SG.SUFFIX_NUM
                            END
                        ) AS MAX_SUFFIX
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    WHERE SG.SUFFIX_NUM <= 50
                    GROUP BY ANB.ACCOUNT_NUMBER
                ),

                ACCT_ID_LOOKUP AS (
                    SELECT DISTINCT
                        CAN.ACCT_NBR AS ACTUAL_ACCT_NBR,
                        CAN.ACCT_ID
                    FROM ACCOUNT_NUMBER_BUILD ANB
                    CROSS JOIN SUFFIX_GENERATOR SG
                    INNER JOIN MAX_SUFFIX_FOUND MSF
                        ON ANB.ACCOUNT_NUMBER = MSF.ACCOUNT_NUMBER
                        AND SG.SUFFIX_NUM <= MSF.MAX_SUFFIX
                    INNER JOIN BILLING_OWNER.CI_ACCT_NBR CAN
                        ON CAN.ACCT_NBR = ANB.ACCOUNT_NUMBER || DECODE(SG.SUFFIX_NUM, 0, '', '-' || SG.SUFFIX_NUM)
                )

                SELECT DISTINCT 
                    CAST(AIL.ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    CS.SA_ID,
                    CA.ADJ_ID AS ADJ_ID,        
                    CA.ADJ_TYPE_CD AS ADJ_TYPE,
                    CA.CRE_DT AS ADJ_DATE,
                    CA.ADJ_AMT AS AMOUNT,
                    CATL.DESCR AS REASON_DESC,
                    CA.CAN_RSN_CD AS CANCEL_REASON_CODE
                FROM ACCT_ID_LOOKUP AIL
                INNER JOIN BILLING_OWNER.CI_SA CS 
                    ON CS.ACCT_ID = AIL.ACCT_ID
                INNER JOIN BILLING_OWNER.CI_ADJ CA 
                    ON CA.SA_ID = CS.SA_ID
                INNER JOIN BILLING_OWNER.CI_ADJ_TYPE_L CATL
                    ON CATL.ADJ_TYPE_CD = CA.ADJ_TYPE_CD
                WHERE CA.ADJ_TYPE_CD NOT IN ('CMZEROAD', '2NDADJ', 'ACCADJ', 'PAYINACC', 'PREPAY')
                AND (CA.CAN_RSN_CD = '    ' OR LENGTH(TRIM(CA.CAN_RSN_CD)) = 0 OR CA.CAN_RSN_CD IS NULL)
                ORDER BY CA.CRE_DT
            """

            ADJ_QUERY_INDOFF = """
                WITH MEM_DATA AS (
                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_SUB_MRN = :rmrn
                    AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')

                    UNION ALL

                    SELECT DISTINCT
                        CFD.CM_REGION,
                        CFD.BILLING_ACCT_ID,
                        CFD.CM_SUB_MRN,
                        CFD.CM_MEM_MRN,
                        CFD.CM_MEMBERSHIP_ROLE,
                        CFD.CUST_CL_CD
                    FROM BILLING_OWNER.CM_FME_DATA CFD
                    WHERE CFD.CM_MEM_MRN = :rmrn
                    AND CFD.CUST_CL_CD IN ('INDOFF', 'INDON')
                    AND NOT EXISTS (
                        SELECT 1
                        FROM BILLING_OWNER.CM_FME_DATA
                        WHERE CM_SUB_MRN = :rmrn
                        AND CUST_CL_CD IN ('INDOFF', 'INDON')
                    )
                )

                SELECT DISTINCT 
                    CAST(MD.BILLING_ACCT_ID AS VARCHAR(50)) AS BILLING_ACCT_ID,
                    CS.SA_ID,
                    CA.ADJ_ID AS ADJ_ID,        
                    CA.ADJ_TYPE_CD AS ADJ_TYPE,
                    CA.CRE_DT AS ADJ_DATE,
                    CA.ADJ_AMT AS AMOUNT,
                    CATL.DESCR AS REASON_DESC,
                    CA.CAN_RSN_CD AS CANCEL_REASON_CODE
                FROM MEM_DATA MD
                INNER JOIN BILLING_OWNER.CI_SA CS 
                    ON CS.ACCT_ID = MD.BILLING_ACCT_ID
                INNER JOIN BILLING_OWNER.CI_ADJ CA 
                    ON CA.SA_ID = CS.SA_ID
                INNER JOIN BILLING_OWNER.CI_ADJ_TYPE_L CATL
                    ON CATL.ADJ_TYPE_CD = CA.ADJ_TYPE_CD
                WHERE CA.ADJ_TYPE_CD NOT IN ('CMZEROAD', '2NDADJ', 'ACCADJ', 'PAYINACC', 'PREPAY')
                AND (CA.CAN_RSN_CD = '    ' OR LENGTH(TRIM(CA.CAN_RSN_CD)) = 0 OR CA.CAN_RSN_CD IS NULL)
                ORDER BY CA.CRE_DT
            """

            TERM_QUERY = """
                SELECT DISTINCT
                    TPM.REGION_PREFIXED_MRN,
                    TC.SUBSCRIBER_NAME,
                    -- TPM.ID_VALUE AS MRN_NUMBER,
                    -- TPM.REGION_CODE,
                    TPC.PERSON_REL_TO_SUBSCRIBER_CODE,
                    TC.PLAN_GROUP_ID,
                    TPGI.PLAN_GROUP_NAME,
                    -- TC.SUBSCRIBER_ID,
                    TC.COVERAGE_START_DATE,
                    TC.COVERAGE_END_DATE,
                    TPC.EFFECTIVE_END_DATE AS COVERAGE_END_DATE_2,
                    -- TC.COVERAGE_ENROLL_REASON_CODE,
                    -- TC.COVERAGE_EFFECTIVE_DATE_CHANGE_REASON_CODE,
                    TC.COVERAGE_TERM_REASON_CODE,
                    -- TPGI.DIVISION_ID,
                    -- TPGI.ELIGIBILITY_SUBGROUP_ID,
                    TCP.RETRO_TERMINATION_DATE_WINDOW,
                    TCP.FUTURE_TERMINATION_DATE_WINDOW
                FROM MEMBER_USER.TAP_PERSON_MRN TPM
                INNER JOIN MEMBER_USER.TAP_PERSON_COVERAGE TPC 
                ON TPC.PERSON_ID = TPM.PERSON_ID
                INNER JOIN MEMBER_USER.TAP_COVERAGE TC 
                ON TC.COVERAGE_ID = TPC.COVERAGE_ID
                INNER JOIN MEMBER_USER.TAP_PLAN_GROUP TPGI 
                ON TC.PLAN_GROUP_ID = TPGI.PLAN_GROUP_ID
                LEFT JOIN MEMBER_USER.TAP_DIVISION_PLAN_GROUP TDPG
                ON TDPG.PLAN_GROUP_ID = TPGI.PLAN_GROUP_ID
                LEFT JOIN MEMBER_USER.TAP_DIVISION_CUSTOMER_PROFILE TDCP 
                ON TDCP.DIVISION_ID = TDPG.DIVISION_ID
                LEFT JOIN MEMBER_USER.TAP_CUSTOMER_PROFILE TCP 
                ON TCP.CUSTOMER_PROFILE_ID = TDCP.CUSTOMER_PROFILE_ID
                WHERE TPM.REGION_PREFIXED_MRN = :rmrn
            """

            EPDS_BASE_QUERY = """
            WITH fi_f AS (
                SELECT region_code,  
                    interchange_control_number,         
                    source_file_name,
                    file_type,
                    interchange_timestamp
                FROM RAWDATA_USER.FILE_INFO
                WHERE file_type IN (
                        SELECT TRIM(REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL))
                        FROM dual
                        CONNECT BY REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL) IS NOT NULL
                    )           
                    AND region_code = :p_region_code 
                    AND (:p_file_received_start_date IS NULL 
                        OR interchange_timestamp >= TO_TIMESTAMP(:p_file_received_start_date, 'MM/DD/YYYY'))
                    AND (:p_file_received_end_date IS NULL
                        OR interchange_timestamp < TO_TIMESTAMP(:p_file_received_end_date, 'MM/DD/YYYY') + INTERVAL '1' DAY) -- inclusive end date
            ),
            hc_f AS (
                SELECT exchange_subscriber_id,
                    region_code, 
                    interchange_control_number,
                    transactionset_control_number,          
                    source_file_name,
                    coverage_start_date,
                    coverage_end_date,
                    BENEFIT_PLAN_ID,
                    exchange_policy_id           
                FROM RAWDATA_USER.HEALTH_COVERAGE   
                WHERE (
                    :p_exchange_subscriber_id IS NOT NULL
                    AND exchange_subscriber_id = :p_exchange_subscriber_id 
                    )
                OR (
                    :p_exchange_policy_id IS NOT NULL
                    AND exchange_policy_id = :p_exchange_policy_id
                    )
            ),
            base_q AS (
                SELECT
                    CASE
                        WHEN TO_NUMBER(hcm.maintenance_type_code) = 21 THEN 'Adds'
                        WHEN TO_NUMBER(hcm.maintenance_type_code) = 1  THEN 'Changes'
                        WHEN TO_NUMBER(hcm.maintenance_type_code) = 24
                            AND (hc.coverage_start_date = hc.coverage_end_date
                                OR (hc.coverage_start_date IS NULL AND hc.coverage_end_date IS NULL))
                            THEN 'Cancelations'
                        WHEN TO_NUMBER(hcm.maintenance_type_code) = 24
                            AND (hc.coverage_start_date <> hc.coverage_end_date
                                OR hc.coverage_start_date IS NULL
                                OR hc.coverage_end_date IS NULL)
                            THEN 'Terminations'
                        WHEN TO_NUMBER(hcm.maintenance_type_code) = 25 THEN 'Reinstatements'
                        ELSE 'Others'
                    END AS "Transaction Type",
                    TO_CHAR(
                        COALESCE(
                            hcm.effective_start_date,
                            hc.coverage_start_date,
                            hcm.effective_end_date,
                            hc.coverage_end_date
                        ),
                        'YYYY'
                    ) AS "Coverage Year",
                    fi.interchange_timestamp,
                    fi.source_file_name,
                    hc.exchange_policy_id,
                    md.person_type_code,
                    md.first_name || ' ' || md.last_name AS member_name,
                    hcm.health_coverage_member_ik,
                    fi.file_type,                   
                    TO_CHAR(COALESCE (hcm.effective_start_date, hc.coverage_start_date),'YYYYMMDD') AS "Coverage Start Date",
                    TO_CHAR(COALESCE (hcm.effective_end_date, hc.coverage_end_date),'YYYYMMDD') AS "Coverage End Date",
                    hc.benefit_plan_id,
                    CASE
                       WHEN TO_NUMBER (hcm.MAINTENANCE_TYPE_CODE) = 24
                       THEN
                           cw1.DESCRIPTION
                    END AS "Termination Reason"
                FROM fi_f fi
                JOIN hc_f hc
                    ON fi.region_code = hc.region_code
                    AND fi.interchange_control_number = hc.interchange_control_number
                    AND fi.source_file_name = hc.source_file_name
                LEFT JOIN RAWDATA_USER.HEALTH_COVERAGE_MEMBER hcm
                    ON hc.region_code = hcm.region_code
                    AND hc.interchange_control_number = hcm.interchange_control_number
                    AND hc.transactionset_control_number = hcm.transactionset_control_number
                    AND hc.source_file_name = hcm.source_file_name
                LEFT JOIN DH_COMMON_USER.LIST_VALUE cw1
                    ON (    hcm.MAINTENANCE_REASON_CODE = TRIM (cw1.code)
                           AND cw1.LIST_NAME = 'MAINTENANCE_REASON_CODE'
                           AND cw1.DOMAIN_CATEGORY_CODE = 'RAWDATA'
                           AND cw1.record_status_code <> 'D')
                LEFT JOIN RAWDATA_USER.MEMBER_DEMOGRAPHICS md
                    ON md.HEALTH_COVERAGE_MEMBER_IK = hcm.HEALTH_COVERAGE_MEMBER_IK
                    AND md.region_code = hcm.region_code
                    AND md.interchange_control_number = hcm.interchange_control_number
                    AND md.transactionset_control_number = hcm.transactionset_control_number
                    AND md.source_file_name = hcm.source_file_name
                WHERE md.person_type_code in ('SUBSCRIBER', 'MEMBER')
            )
            SELECT                
                "Transaction Type",
                "Termination Reason",
                "Coverage Year",
                TO_CHAR(interchange_timestamp, 'YYYYMMDD') AS "File Received Date",
                source_file_name AS "File Name",
                exchange_policy_id AS "Policy ID",
                person_type_code AS "Member Type",
                benefit_plan_id AS "QHP ID",
                "Coverage Start Date",
                "Coverage End Date",
                member_name AS "Member Name",
                file_type AS "Source File"                           
            FROM base_q
            WHERE "Coverage Year" IN (
                SELECT TRIM(BOTH '"' FROM TRIM(BOTH '''' FROM TRIM(REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL))))
                FROM dual
                CONNECT BY REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL) IS NOT NULL
            )
            ORDER BY interchange_timestamp DESC,
            CASE
                    WHEN person_type_code = 'SUBSCRIBER' THEN 0
                    WHEN person_type_code = 'MEMBER' THEN 1
                    ELSE 2
            END,
                health_coverage_member_ik DESC,
                member_name"""

            EPDS_DEMOGRAPHICS_QUERY = """
            WITH fi_f AS (
                SELECT region_code,  
                    interchange_control_number,         
                    source_file_name,
                    file_type,
                    interchange_timestamp
                FROM RAWDATA_USER.FILE_INFO
                WHERE file_type IN (
                        SELECT TRIM(REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL))
                        FROM dual
                        CONNECT BY REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL) IS NOT NULL
                    )           
                AND region_code = :p_region_code 
                AND (:p_file_received_start_date IS NULL 
                    OR interchange_timestamp >= TO_TIMESTAMP(:p_file_received_start_date, 'MM/DD/YYYY'))
                AND (:p_file_received_end_date IS NULL
                    OR interchange_timestamp < TO_TIMESTAMP(:p_file_received_end_date, 'MM/DD/YYYY') + INTERVAL '1' DAY)
            ),
            hc_f AS (
                SELECT exchange_subscriber_id,
                    region_code, 
                    interchange_control_number,
                    transactionset_control_number,          
                    source_file_name,
                    coverage_start_date,
                    coverage_end_date,
                    exchange_policy_id           
                FROM RAWDATA_USER.HEALTH_COVERAGE   
                WHERE ( :p_exchange_subscriber_id IS NOT NULL
                        AND exchange_subscriber_id = :p_exchange_subscriber_id )
                OR ( :p_exchange_policy_id IS NOT NULL
                        AND exchange_policy_id = :p_exchange_policy_id )
            ),
            ma_f AS (
                SELECT ma.region_code,
                    ma.interchange_control_number,
                    ma.transactionset_control_number,
                    ma.source_file_name,
                    ma.health_coverage_member_ik,
                    ma.person_type_code,
                    MAX(CASE
                            WHEN ma.address_type_code = 'RESIDENTIAL' THEN
                                ma.address_line_1 || ',' || ma.address_line_2 || ',' || ma.city || ',' || ma.state_code || ',' || ma.postal_code
                        END) AS physical_address,
                    MAX(CASE
                            WHEN ma.address_type_code = 'MAILING' THEN
                                ma.address_line_1 || ',' || ma.address_line_2 || ',' || ma.city || ',' || ma.state_code || ',' || ma.postal_code
                        END) AS mailing_address
                FROM RAWDATA_USER.MEMBER_ADDRESS ma
                WHERE ma.person_type_code IN ('SUBSCRIBER', 'MEMBER')
                GROUP BY ma.region_code,
                        ma.interchange_control_number,
                        ma.transactionset_control_number,
                        ma.source_file_name,
                        ma.health_coverage_member_ik,
                        ma.person_type_code
            ),
            base_q AS (
                SELECT       
                    TO_CHAR(
                        COALESCE(hcm.effective_start_date, hc.coverage_start_date, hcm.effective_end_date, hc.coverage_end_date),
                        'YYYY'
                    ) AS "Coverage Year",
                    fi.interchange_timestamp,
                    fi.source_file_name,
                    md.person_type_code,
                    md.first_name || ' ' || md.last_name AS member_name,
                    hcm.health_coverage_member_ik,
                    fi.file_type,
                    ma_f.physical_address,
                    ma_f.mailing_address,
                    md.gender_code AS "Legal Sex",
                    TO_CHAR (md.birth_date, 'YYYYMMDD')  AS "DOB",
                    hc.exchange_policy_id
                FROM fi_f fi
                JOIN hc_f hc
                ON fi.region_code = hc.region_code
                AND fi.interchange_control_number = hc.interchange_control_number
                AND fi.source_file_name = hc.source_file_name
                LEFT JOIN RAWDATA_USER.HEALTH_COVERAGE_MEMBER hcm
                ON hc.region_code = hcm.region_code
                AND hc.interchange_control_number = hcm.interchange_control_number
                AND hc.transactionset_control_number = hcm.transactionset_control_number
                AND hc.source_file_name = hcm.source_file_name
                LEFT JOIN RAWDATA_USER.MEMBER_DEMOGRAPHICS md
                ON md.health_coverage_member_ik = hcm.health_coverage_member_ik
                AND md.region_code = hcm.region_code
                AND md.interchange_control_number = hcm.interchange_control_number
                AND md.transactionset_control_number = hcm.transactionset_control_number
                AND md.source_file_name = hcm.source_file_name
                LEFT JOIN ma_f
                ON ma_f.health_coverage_member_ik = md.health_coverage_member_ik
                AND ma_f.region_code = md.region_code
                AND ma_f.interchange_control_number = md.interchange_control_number
                AND ma_f.transactionset_control_number = md.transactionset_control_number
                AND ma_f.source_file_name = md.source_file_name
                AND ma_f.person_type_code = md.person_type_code
                WHERE md.person_type_code IN ('SUBSCRIBER', 'MEMBER')
            )

            --physical address, Name, legal sex, dob, mailing address 
            SELECT
                TO_CHAR(interchange_timestamp, 'YYYYMMDD') AS "File Received Date",
                exchange_policy_id AS "Policy ID",
                physical_address AS "Physical Address",
                member_name AS "Name",   
                "Legal Sex",
                "DOB", 
                mailing_address AS "Mailing Address"
            FROM base_q
            WHERE "Coverage Year" IN (
                SELECT TRIM(BOTH '"' FROM TRIM(BOTH '''' FROM TRIM(REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL))))
                FROM dual
                CONNECT BY REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL) IS NOT NULL
            )
            ORDER BY interchange_timestamp DESC,
                source_file_name,
                CASE
                    WHEN person_type_code = 'SUBSCRIBER' THEN 0
                    WHEN person_type_code = 'MEMBER' THEN 1
                    ELSE 2
                END,
                health_coverage_member_ik DESC,
                member_name
            """

            EPDS_FINANCIAL_QUERY = """
            WITH fi_f AS (
                SELECT fi.region_code,
                    fi.interchange_control_number,
                    fi.source_file_name,
                    fi.file_type,
                    fi.interchange_timestamp,
                    fi.jurisdiction
                FROM RAWDATA_USER.FILE_INFO fi
                WHERE file_type IN (
                        SELECT TRIM(REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL))
                        FROM dual
                        CONNECT BY REGEXP_SUBSTR(:p_file_types, '[^,]+', 1, LEVEL) IS NOT NULL
                    )           
                    AND region_code = :p_region_code 
                    AND (:p_file_received_start_date IS NULL 
                        OR interchange_timestamp >= TO_TIMESTAMP(:p_file_received_start_date, 'MM/DD/YYYY'))
                    AND (:p_file_received_end_date IS NULL
                        OR interchange_timestamp < TO_TIMESTAMP(:p_file_received_end_date, 'MM/DD/YYYY') + INTERVAL '1' DAY) -- inclusive end date
            ),
            hc_f AS (
                SELECT exchange_subscriber_id,
                    exchange_policy_id,   
                    region_code, 
                    interchange_control_number,
                    transactionset_control_number,          
                    source_file_name,
                    coverage_start_date,
                    coverage_end_date           
                FROM RAWDATA_USER.HEALTH_COVERAGE   
                WHERE (
                    :p_exchange_subscriber_id IS NOT NULL
                    AND exchange_subscriber_id = :p_exchange_subscriber_id
                )
                OR (
                    :p_exchange_policy_id IS NOT NULL
                    AND exchange_policy_id = :p_exchange_policy_id
                )
            ),
            hce_agg AS (
                SELECT hce.region_code,
                    hce.interchange_control_number,
                    hce.transactionset_control_number,
                    hce.source_file_name,
                    MAX(CASE WHEN hce.entity_type = 'THIRD_PARTY_PAYER' THEN hce.name END)    AS tpp_name,
                    MAX(CASE WHEN hce.entity_type = 'THIRD_PARTY_PAYER' THEN hce.npn_tin END) AS tpp_id
                FROM RAWDATA_USER.HEALTH_COVERAGE_EXTERNAL_ENTITY hce
                GROUP BY hce.region_code,
                        hce.interchange_control_number,
                        hce.transactionset_control_number,
                        hce.source_file_name
            )
            SELECT
                TO_CHAR(fi.interchange_timestamp, 'YYYYMMDD') AS "File Received Date",               
                fi.file_type AS "File Type",             
                hc.exchange_policy_id AS "Policy ID",
                md.person_type_code AS "Person Type Code",
                hc.exchange_subscriber_id AS "Subscriber ID",
                TO_CHAR(hcp.effective_start_date, 'YYYYMMDD') AS "FinEffective Date",
                hcp.total_premium_amount AS "Total Premium Amount",                
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND hcp.APTC_AMOUNT is not null
                    THEN TO_CHAR (hcp.EFFECTIVE_START_DATE,'YYYYMMDD')
                END AS "APTC Date",                  
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y'
                    THEN hcp.APTC_AMOUNT
                END AS "APTC Amount", 
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND fi.jurisdiction <> 'CO' AND hcp.OTHER_PAYER_AMOUNT_2 is not null
                    THEN TO_CHAR (hcp.EFFECTIVE_START_DATE, 'YYYYMMDD')
                END AS "State Subsidy Date",                          
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND fi.jurisdiction <> 'CO'
                    THEN hcp.OTHER_PAYER_AMOUNT_2
                END AS "State Subsidy Amount", 
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND hcp.TOTAL_RESPONSIBILITY_AMOUNT is not null
                    THEN TO_CHAR (hcp.EFFECTIVE_START_DATE, 'YYYYMMDD')
                END AS "Total Responsible Date",                      
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y'
                    THEN hcp.TOTAL_RESPONSIBILITY_AMOUNT
                END AS "Total Responsible Amount", 
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND hcp.CSR_AMOUNT is not null
                    THEN TO_CHAR (hcp.EFFECTIVE_START_DATE, 'YYYYMMDD')
                END AS "CSR Date",                                    
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y'
                    THEN hcp.CSR_AMOUNT
                END AS "CSR Amount",  
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND fi.jurisdiction = 'CA' AND hcp.OTHER_PAYER_AMOUNT_1 is not null
                    THEN TO_CHAR (hcp.EFFECTIVE_START_DATE, 'YYYYMMDD')
                END AS "CA Premium Credit Date",
                CASE
                    WHEN hcm.SUBSCRIBER_INDICATOR = 'Y' AND fi.jurisdiction = 'CA'
                    THEN hcp.OTHER_PAYER_AMOUNT_1
                END AS "CA Premium Credit Amount",
                hce.tpp_name AS "TPP Name",
                hce.tpp_id AS "TPP ID",
                CASE
                    WHEN TO_NUMBER(hcm.maintenance_type_code) = 21 THEN 'Adds'
                    WHEN TO_NUMBER(hcm.maintenance_type_code) = 1  THEN 'Changes'
                    WHEN TO_NUMBER(hcm.maintenance_type_code) = 24
                        AND (hc.coverage_start_date = hc.coverage_end_date
                            OR (hc.coverage_start_date IS NULL AND hc.coverage_end_date IS NULL))
                        THEN 'Cancelations'
                    WHEN TO_NUMBER(hcm.maintenance_type_code) = 24
                        AND (hc.coverage_start_date <> hc.coverage_end_date
                            OR hc.coverage_start_date IS NULL
                            OR hc.coverage_end_date IS NULL)
                        THEN 'Terminations'
                    WHEN TO_NUMBER(hcm.maintenance_type_code) = 25 THEN 'Reinstatements'
                    ELSE 'Others'
                END AS "Transaction Type Description"
            FROM fi_f fi
            JOIN hc_f hc
            ON fi.region_code = hc.region_code
            AND fi.interchange_control_number = hc.interchange_control_number
            AND fi.source_file_name = hc.source_file_name
            LEFT JOIN RAWDATA_USER.HEALTH_COVERAGE_MEMBER hcm
            ON hc.region_code = hcm.region_code
            AND hc.interchange_control_number = hcm.interchange_control_number
            AND hc.transactionset_control_number = hcm.transactionset_control_number
            AND hc.source_file_name = hcm.source_file_name
            LEFT JOIN RAWDATA_USER.HEALTH_COVERAGE_PREMIUM hcp
            ON hc.transactionset_control_number = hcp.transactionset_control_number
            AND hc.region_code = hcp.region_code
            AND hc.interchange_control_number = hcp.interchange_control_number
            AND hc.source_file_name = hcp.source_file_name            
            LEFT JOIN hce_agg hce
            ON hce.region_code = hcm.region_code
            AND hce.interchange_control_number = hcm.interchange_control_number
            AND hce.transactionset_control_number = hcm.transactionset_control_number
            AND hce.source_file_name = hcm.source_file_name
            LEFT JOIN RAWDATA_USER.MEMBER_DEMOGRAPHICS md
            ON md.health_coverage_member_ik = hcm.health_coverage_member_ik
            AND md.region_code = hcm.region_code
            AND md.interchange_control_number = hcm.interchange_control_number
            AND md.transactionset_control_number = hcm.transactionset_control_number
            AND md.source_file_name = hcm.source_file_name
                WHERE md.person_type_code = 'SUBSCRIBER'
            AND (
                    :p_coverage_year IS NULL
                    OR TO_CHAR(
                        COALESCE(
                            hcm.effective_start_date,
                            hc.coverage_start_date,
                            hcm.effective_end_date,
                            hc.coverage_end_date
                        ),
                        'YYYY'
                    ) IN (
                        SELECT TRIM(BOTH '"' FROM TRIM(BOTH '''' FROM TRIM(REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL))))
                        FROM dual
                        CONNECT BY REGEXP_SUBSTR(:p_coverage_year, '[^,]+', 1, LEVEL) IS NOT NULL
                    )
                )  
            """

            EPDS_FIND_MRN_QUERY = """
            SELECT
                c.GROUP_SUBSCRIBER_ID,
                c.REGION_CODE,
                c.EXCHANGE_POLICY_ID,
                c.SUBSCRIBER_ID AS MRN,
                CASE
                    WHEN c.REGION_CODE NOT IN ('SCR', 'NCR') THEN c.REGION_CODE || c.SUBSCRIBER_ID
                    ELSE c.SUBSCRIBER_ID
                END AS RMRN                
            FROM MEMBER_USER.TAP_COVERAGE c
            WHERE (
                    :p_exchange_subscriber_id IS NOT NULL
                    AND c.GROUP_SUBSCRIBER_ID = :p_exchange_subscriber_id
                )
                OR (
                    :p_exchange_policy_id IS NOT NULL
                    AND c.EXCHANGE_POLICY_ID = :p_exchange_policy_id
                )
            """

            # Insert document
            documents = [
                {
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "PREM_QUERY_INDON",
                    "query": PREM_QUERY_INDON,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "PREM_QUERY_INDOFF",
                    "query": PREM_QUERY_INDOFF,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "CURRENT_BALANCE_QUERY",
                    "query": CURRENT_BALANCE_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "ELGB_QUERY",
                    "query": ELGB_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "FS_CAOFF_MBR_QUERY",
                    "query": FS_CAOFF_MBR_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "INV_QUERY",
                    "query": INV_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "INV_QUERY_INDOFF",
                    "query": INV_QUERY_INDOFF,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "PAYMNT_ADJ_QUERY",
                    "query": PAYMNT_ADJ_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "PAYMNT_ADJ_QUERY_INDOFF",
                    "query": PAYMNT_ADJ_QUERY_INDOFF,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "ADJ_QUERY",
                    "query": ADJ_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "ADJ_QUERY_INDOFF",
                    "query": ADJ_QUERY_INDOFF,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "TERM_QUERY",
                    "query": TERM_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "EPDS_BASE_QUERY",
                    "query": EPDS_BASE_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "EPDS_DEMOGRAPHICS_QUERY",
                    "query": EPDS_DEMOGRAPHICS_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "EPDS_FINANCIAL_QUERY",
                    "query": EPDS_FINANCIAL_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                },{
                    "type": "SQLQuery",
                    "id": str(uuid.uuid4()),
                    "name": "EPDS_FIND_MRN_QUERY",
                    "query": EPDS_FIND_MRN_QUERY,        
                    "createdAt": datetime.utcnow(),
                    "updatedAt": datetime.utcnow(),
                    "createdBy": nuid,
                    "updatedBy": nuid,
                    "app": "SmartNotes"
                }                       
            ]

            # Upsert all documents (update if exists, insert if not)
            inserted_count = 0
            updated_count = 0
            
            for doc in documents:
                query_name = doc["name"]
                
                # Extract createdAt and createdBy to only set on insert (not update)
                created_at = doc.get("createdAt")
                created_by = doc.get("createdBy")
                
                # Remove from doc to avoid overwriting on update
                update_doc = {k: v for k, v in doc.items() if k not in ["createdAt", "createdBy"]}
                
                result = collection.update_one(
                    {"name": query_name},
                    {
                        "$set": update_doc,  # Update these fields on both insert and update
                        "$setOnInsert": {    # Only set these fields on initial insert
                            "createdAt": created_at,
                            "createdBy": created_by
                        }
                    },
                    upsert=True
                )
                if result.upserted_id:
                    inserted_count += 1
                elif result.modified_count > 0:
                    updated_count += 1
                logging.info(f"Processed query '{query_name}': {'Inserted (New)' if result.upserted_id else 'Updated (Existing)'}")

            count = collection.count_documents({})
            return {"status": "success", "message": f"Inserted: {inserted_count}, Updated: {updated_count}", "total": count}
        
        except Exception as query_error:
            logging.error(f"Failed to insert documents: {str(query_error)}")
            raise ValueError(f"Document insertion failed: {str(query_error)}")
    
    except ValueError as ve:
        logging.error(f"Validation error: {ve}")
        return {"status": "error", "message": str(ve)}
    except Exception as e:
        logging.error(f"Unexpected error in mongo_route: {e}")
        return {"status": "error", "message": f"An unexpected error occurred: {str(e)}"}
    finally:
        if client:
            client.close()
            logging.info("MongoDB connection closed")



