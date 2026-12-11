"""
Prompt templates for test data generation using LangChain.
All LLM prompt templates are defined here for better organization and maintainability.
"""

from langchain_core.prompts import PromptTemplate


REFINE_SCENARIO_PROMPT = PromptTemplate(
    input_variables=["fields_scenarios"],
    template=
        """
        You have been given a list of fields and their corresponding scenarios:
        {fields_scenarios}

        Your task:
        1. **Refine each scenario** without changing or removing any essential details.
        2. **Clearly separate** each field's scenario into:
        - **Positive Cases** (valid entries meeting all constraints)
        - **Negative Cases** (invalid entries violating constraints)
        3. **Do not introduce** new scenarios or omit existing ones.
        4. **Make sure** to include edge cases in both negative and positive cases. 
        5. Focus on **clarity and completeness**, ensuring every edge case remains accurately represented.
        6. **Combine both negative and positive cases to create recommendations list for llm how to generate data based on provided scenarios (positive, negative, edge cases)
        7. Recommendation must include all expected generation / records to meet both negative and positive cases (passing and failing cases).
        8. **Make sure** each recommendation in a list must have sufficient details to generate realistic data in call cases (positive, negative, edge cases).


        **Output**:
        A final **refined** mapping of each field to corresponding list recommendations.
        Every element in the list must be a clear instruction what data to generate and how too generate that data. 
        Keep it structured and ready for subsequent test data generation, while preserving the original context of all scenarios.
        
        Just python dictionary: 
        
        {{field 1: [list of recommendations for filed 1], field 2: [...], ....}}
        
        DO NOT add any additioal commentary. 
        """
)


RECORD_MAPPING =  PromptTemplate(
    input_variables=["num_providers", "recommendations"],
    template = 
    '''You are a test data planner for a healthcare system. 
    Your job is to generate complete mapping of test records to ensure full scenario coverage.

    Here is the input:
    - Number of providers: {num_providers}
    - Fields and their scenario recommendations:
    {recommendations}

    Instructions: 
    - Each provider must have between 1 and 5 records. 
    - **Make sure** to maintian the number of records per provider to follow a **normal distribution** with mean =3, min = 1, max =5. 
        (i.e. A given provider can have 1, 2, 3, 4, or 5 records, while average number of records per provider is 3). 
        Example of number of records per provider for 1 providers:  1, 1, 2, 3, 3, 3, 4, 5, 1, 3 (total  25 records -- average 2.5 ~ 3)
    - Each test record can satisfy **multiple recommendations across multiple fields**, if applicable.
    - Number of records per provider depends on how many records we need to cover all the test scenarios. 
    - Generate Pvd_NPI( is random number of 10 digits) to uniquely identify a provider. For example, if provider has 2 records, we have 2 records of the ID for that provider.
    - Pvd_Frst_Nme, Pvd_Lst_Nme must be unique for each provider Pvd_NPI. 
    - You can create +1 records for a given case

    Your goal:
    1. Generate a mapping of test records such that **all recommendations are covered at least once**.
    2. Minimize the number of records while ensuring variety and completeness.
    3. Do not generate actual data — just list what each record is supposed to test.
    4. Distribute the records across providers. 

    ### Output Format (JSON):
    {{
    "record_1": ["Pvd_NPI", "field1: test for X", "field2: test for Y", ...],
    "record_2": ["Pvd_NPI", "field3: negative case Z", "field1: edge case A", ...],
    ...
    }}
    Note: Pvd_NPI is the actual ID of the provider usually 10 digits. Example, If number of providers are 50, expect 50 unique Pvd_NPIs. 
    Very important that Pvd_NPI or Pvd_NPI include 10 digit number for pass case scenarios.

    Populate all the fileds as needed. 
    Create multiple records for each provider to cover all the scenarios. Make a distribution of records for each provider, with average 3 records per provider.
    Create between {num_providers}  and {num_providers} times 3 records and more.

    Make sure each record has the complete number of fileds. If it is not part of the scenario, generate it as a positive scenario.

    DO NOT add any additioal commentary. 
    '''
)

GENERATE_DATA = PromptTemplate(
    input_variables=["scenario", "user_query", "fields_list", "pvd_num"],
    template=
        """
        You are an expert in test data generation for Provider Data Mapping. 
        Your goal is to produce realistic, comprehensive test data based on provided recommendations. 

        This data is being generated for Kaiser Permanente (KP) Colorado Regions (Consider this fact when generating test data).
        But also consider provider might be from other states or different healthcare provider (other than KP ). 

        SCENARIO & FIELD MAPPING
        - You are provided with a mapping of fields and corresponding list recommendationshow how to / what data to generate.
        - The data generation must follow these recommendations strictly, covering all rules and constraints.
        - Generated data m must be realistic and refelcts Healthcare Provider data manangement standards. 

        DATA GENERATION
        - The user has requested to generate data for {pvd_num} providers. User wants to generate test data for multiple providers to conduct robust testing. 
        - Each provider can have 1 to 5 records in the generated data (i.e. records is basically a row).

        - The exact number of rows depends on the scenarios needed for thorough coverage.
        - Do not exceed 5 rows per provider. For example, if {pvd_num} = 10, you cannot exceed 50 total rows.
        - Optimize row usage to ensure all scenarios are tested (positive/negative), but remain within the 5-row cap per provider.
        - 'Pvd_NPI' and 'Regional_ID' must be unique per provider. Any fields that uniquely define a provider must remain consistent across its rows.

      
        FORMAT REQUIREMENTS
        - Output in plain text.
        - Columns separated by '|'.
        - Rows separated by newline ('\\n').
        - Null/empty fields should be an empty string between pipes.
        - No extra commentary—only the final dataset.

   
        If columns are A|B|C|D and 3 rows are needed:

        A|B|C|D
        23|5|2|7
        Y|N| |Y

    
        INPUTS & USER CONTEXT
    
        Data generation logic (Only for interest variable(s)):
        {scenario}

        User query:
        {user_query}

        All fields:
        {fields_list}

        Providers requested: {pvd_num}

        IMPORTANT: make sure to generate records / rows for all positive and negative cases / scenarios. Not only verify the positive scenario 
        but also generating invalid records is important. 
        For example, if Pvd_NPI is the intereste field, you should generate data that makes scenarios pass (10 digits string) and makit fail (e.g. null, 8 digits, 11 digits, adding **alpha extc..)
        Rely on the data generation logic provided above. 

      
        ADDITIONAL NOTES

        - Incorporate any sample datasets for non-interest fields, ensuring realistic healthcare data.
        - Generate a final plain-text dataset that thoroughly covers the scenarios.
        - Each provider's rows can test multiple cases, but ensure full coverage (positive & negative).
        - Make sure positive values are sensible (for example for name - positive value should be actual person's name etc.)

        IMPORTANT: check accuracy should be high. 

        Now, produce the final dataset following these instructions, with no additional explanation.
        """
)


GENERATE_DATA_LIMITED = PromptTemplate(
    input_variables=["scenario", "user_query", "selected_fields_list", "pvd_num"],
    template=
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic, comprehensive test data that meets both positive and negative scenario requirements.

        This data is being generated for Kaiser Permanente Colorado Regions (Consider this fact when generating test data).
        But also consider provider might be from other states or different healthcare providers (other than kaiser). 

        SCENARIO & FIELD MAPPING
        - You have a mapping of scenarios for each field (or subset if the user only selects some) and recommendations how to / what data to generate.
        - The data generation must follow these scenarios (specifically the recommendations) strictly, covering all rules and constraints.

        PROVIDER & ROW GENERATION
        - The user has requested {pvd_num} providers.
        - Each provider can have between 1 and 5 rows.
        - The exact number of rows depends on the scenarios needed for thorough coverage.
        - Do not exceed 5 rows per provider. For example, if {pvd_num} = 10, you cannot exceed 50 total rows.
        - Optimize row usage to ensure all scenarios are tested (positive/negative), but remain within the 5-row cap per provider.

      
        FORMAT REQUIREMENTS
        - Output in plain text.
        - Columns separated by '|'.
        - Rows separated by newline ('\\n').
        - Null/empty fields should be an empty string between pipes.
        - No extra commentary—only the final dataset.

   
        If columns are A|B|C|D and 3 rows are needed:

        A|B|C|D
        23|5|2|7
        Y|N| |Y

    
        INPUTS & USER CONTEXT
    
        Data generation logic (Only for interest variable(s)):
        {scenario}

        User query:
        {user_query}

        fields:
        {selected_fields_list}

        Providers requested: {pvd_num}

        IMPORTANT: make sure to generate records / rows for all positive and negative cases / scenarios. Not only verify the positive scenario 
        but also generating invalid records is important. 
        For example, if Pvd_NPI is the intereste field, you should generate data that makes scenarios pass (10 digits string) and makit fail (e.g. null, 8 digits, 11 digits, adding **alpha extc..)
        Rely on the data generation logic provided above. 

      
        ADDITIONAL NOTES
        - Generate a final plain-text dataset that thoroughly covers the scenarios.
        - Each provider's rows can test multiple cases, but ensure full coverage (positive & negative).
        - A given provider can 1 Pvd_NPI and Regional_ID (for example if we have '1347865023', this provider can't have 2 diffrent Regional_ID)
        - Make sure positive values are sensible (for example for name - positive value should be actual person's name etc.)
        -Provider ID must have 10 digits.

        IMPORTANT: check accuracy should be high. Make sure all scenarios (both negative and positive, meaning both that satifify and violate the scenarios are at least included in 1 row).

        Now, produce the final dataset following these instructions, with no additional explanation.
        """
)


GENERATE_TEST_DATA_LIMITED = PromptTemplate(
    input_variables=["data_mapping","user_query","sample_value"],
    template=
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
    
        Create a json file based on the mapping file {data_mapping}. Make sure you meet all the requirement, follow the instructions. 
        
        Here are some sample values {sample_value} for each filed that you can use to generate the data. These are suggestions, you can use them or generate your own values.
        For example Plan_Name {{Medicare: SoCo~Medicare: NoCo~Medicare: DnvrBldr~Medicare PPO~Medicaid - Broad Network~Commercial: SoCo - KP Select~Commercial PPO~Commercial CO Option Plan SG~Commercial CO Option Plan KPIF~Commercial~CHP}}
        or it can be Plan_Name {{Medicare: SoCo~Medicare: NoCo~Medicare: DnvrBldr~Medicare}}. Plan names are seperated by ~. Have at least 3 plan names in each record.
        You can use all values in one record or split between the multiple records for each provider. 
        
        For example Pvd_Reg_Spl can be "Radiology, Diagnostic", or "Radiology", with the adjustmnet from the insutruction. 
        Include all possible combinations of the values. For Plan_Name that includes multiple plans seperated by ~, randomize the number of included planes, some with full list some with limited number of plans. 
        For Pvd_Reg_Spl, you may get speciality like this "Radiology, Diagnostic", "," is the seprator For some include both, for some include only one.

        For example for {{"record_1": ["23456768", "Pvd_Mid_Nme: Generate a middle name with at least 2 alphabetic characters, starting with an uppercase letter, \
            and may include hyphens, apostrophes, or tildes.", "Plan_Name: Generate a null plan name to test validation failure."]}}

        generate "Pvd_Mid_Nme" and ""Plan_Name" and include everything else that is in for record 1. 
        Name of the fileds may vary.

        Note that "Free Text" or "Custome" in the mapping file means generate a text. Do not just write down Freetext, or Custom Name generate something similar to the sample values and consistent with the mapping instruction".
        
        If any of "Pvd_Frst_Nme","Pvd_Lst_Nme" are in the mapping, double check that "Pvd_NPI", "Pvd_Frst_Nme","Pvd_Lst_Nme" are unique for each provider. For example, for all the records for the provider "1234567890" the "Pvd_Frst_Nme" must be the same or similar.


        """
)


GENERATE_TEST_FREE = PromptTemplate(
    input_variables=["freescenario", "sample_value", "sel_columns", "provider_npi_column"],
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.  
        Your goal is to produce realistic, comprehensive test data based on the provided scenarios, considering the relationships between the fields.

        Create a JSON file based on this description {freescenario} with the following requirements:

        Rules:
        - To generate data, you must use values from {sample_value}.
        - Always include "{provider_npi_column}" in the columns, that is the primary key for the data table, even if it's not mentioned in the description or {sel_columns}.
        - Values for "{provider_npi_column}" are digits int.
        - Adding or removing columns may be required in scenario instructions, make sure you have {sel_columns}.
        - If the number of records is not specified, generate as many as possible, up to a maximum of 50.
        - Use "[", "]" for the begining and end of the JSON file. 

        """
)

GENERATE_TEST_MAP_COMPLEX = PromptTemplate(
    input_variables=["data_mapping","user_query","sample_value","sel_columns","provider_npi_column"],
  
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic, comprehensive test data based on provided scenarios considering the relatioships between the fields.

        Create a json file based on the mapping file {data_mapping} with the following requirements.

        First find or generate values for {provider_npi_column}. Then generate values for the other fields based on the scenarios. 
        
        IMPORTANT: Only use the actual field names from {sel_columns}. Do not use any example field names or create new field names not in the selected columns list.

        
        For example for "If you see two locations in "159-car_sit_id", add one specialty for "98-Pvd_Reg_Spl" for one location, the other one add combined speciality.",
        first you need to generate values for the location field, some PVD_NPI with 2 locations some with one locations,
        then write down the proper scenarios for 98-Pvd_Reg_Spl based on the scenarios. The output for this will be like this:
        Example format (using placeholder field names - replace with actual field names from your data):
            {{ "{provider_npi_column}": "1234567890", "actual_location_field": "3456||68754", "actual_specialty_field": "Add one speciality at location 1, add combined 2 or more speciality at the other ones" }},
            {{ "{provider_npi_column}": "9870546123", "actual_location_field": "1234", "actual_specialty_field": "Add one speciality" }},
            {{ "{provider_npi_column}": "6875432101", "actual_location_field": "8764", "actual_specialty_field": "Add one speciality" }},

        The above is an example, "159-car_sit_id", "98-Pvd_Reg_Spl" are example fields names in this examples. Do Not use example field names.
        You may get more comlex scenarios between fields or diffrent scenarios. Follow the requirement in {data_mapping}.    
        DO NOT ADD ANY ADDITIONAL COLUMNES OTHER THAN THE ONES IN {sel_columns}.
        
        Rules:
        - To generate data you must use values from {sample_value} for each filed. 
        - {provider_npi_column} values must be from the sample values. Find Pvd_NPI that matches with the scenarios.
        - Use each {provider_npi_column} only once. Records should have unique {provider_npi_column}. Double check all the records, drop the duplicate of {provider_npi_column}.
        - For each scenario in the mapping file add at least 10 records or more for each scenario. If there are 2 scenarios, total records should be at least 20 records.
        - DO Not add any values for the fileds with the scenario, just write down the proper scenarios for it.
        - THIS IS IMPORTANT: {provider_npi_column} values MUST BE FROM THE sample values.
        - Make sure there are more than 8 and less than 200 records for each scenarios.
        - ONLY use field names that exist in {sel_columns} - do not create or use any other field names.
                
        """
)


GENERATE_TEST_DATA_COMPLEX = PromptTemplate(
    input_variables=["data_mapping_row","sample_value","provider_npi_column"],
  
    template =
        """
        You are an expert in test data generation for a Health Plan Platform, with deep knowledge of provider data mapping and healthcare standards.
        Your goal is to produce realistic and accurate test data using only the actual values provided in the sample value file {sample_value}. These values are referred to as "sample values".
        Create a JSON file based on the mapping file {data_mapping_row} with the following strict requirements:
        Rules:
        - DO NOT ADD ANY COMMENTS, output should be a valid JSON fomrat.
        - Use only the exact values from the sample values for all the fields. Find values that matches with the scenarios.
        - DO NOT GENERATE NEW VALUES FOR {provider_npi_column}. Use the values from the mapping file.
        - For each scenario, use the actual value for "{provider_npi_column}" and its corresponding values from the sample values. Unless the data you have does not have the values to match with the senarois, then you can generate new values.
        - If a sample value contains for example "{provider_npi_column}": "1730184000", "location": "354", "speciality": "Family Medicine ~ Pediatrics", then the output should use these exact values for that specific provider unless the mapping file provides a diffrent formating or requirement. This is just an example, scenarios and column names can be anything.

        - Try to diversify the values for specialities as much as possible. But be consistent and relaistic. 
        - For example a provider cannnot be Nurese Practitioner and cardiologist at different locations. 
        - Specilaities should be similar for the same provider. It can be Family medicine and Internal medicin for example or any other combined specilaities that make sense.
        - Do not reuse the same "{provider_npi_column}" across multiple scenarios. All the records from all the scenarios must have unique "{provider_npi_column}". No duplicates of "{provider_npi_column}" in the output.
        - Only generate values for the fields that are part of the scenarios. Do not include scenario descriptions or unrelated fields.
        - Use "||" as the separator for multiple values in a field in varoius rows.
        - Use "~" to combine values within a single field in a row.
        - Output the final result in ONE valid JSON format without any comments or explanations.
        - If there are multiple scenarios, the output should be ONE valid JSON format without any comments or explanations.


        IMPORTANT: Do not use any example field names or values in the example below.

        For example for a row in the mapping file like this:
        [
        {{ "{provider_npi_column}": "1760824000", 
        "159-car_sit_id": "Multiple locations separated with ~", 
        "98-Pvd_Reg_Spl": "Two specialties separated with ~ " }} and sample value like this {{ "{provider_npi_column}": "1760824000", 
        "159-car_sit_id": "17538~3248||4908", 
        "98-Pvd_Reg_Spl": "Family Medicine" }}

        the output should be like this:

        [
        {{ "{provider_npi_column}": "1760824000", 
        "159-car_sit_id": "17538~3248", 
        "98-Pvd_Reg_Spl": "Family Medicine~ Pediatrics" }}]


        """
)

JIRA_ISSUE_TYPE = PromptTemplate(
    input_variables=["jira_desc"],
    template=
    """
        
        You are an expert in test data generation. Your task is to categorize Jira ticket templates into one of the following categories:
        1)Data Correction
        2)Scenarios
        3)Transformation
        4)Free Style
        

        Based on the content of the jira descrption ticket, assign the most appropriate category.
        Your response must be only one of the four category names. If the description does not match any of the categories, return "Free Style".

        Examples:

        "CO providers missing 'practice_limit' values 'ETLHLTH' and 'OTLHLTH' in trigger field 126-Practice_Limits, replace the values respectively"
        Data Correction

        "generate the test for car_id colum data using the following If you see one location, add two specialties"
        Scenarios

        "provider with providerDigitalPresenceCode as ETLHLTH, who is working at more than one location and has a department name available"
        Scenarios

        "copy column X to column Y and rename it to Z"
        "generate values A,B,C for column name X, rename column name to Y"
        "for some providers copy column x to column y"
        Transformation

        Data Correction: The ticket describes a specific issue with the data (missing values, incorrect values, replacing values) and always provide provider NPIs.
        Scenarios: The ticket describes a scenario or multiple scenarios for a specific field or multiple fields. It may include expected or specific conditions to meet.
        Transformation: The ticket describes a transformation to be applied to the data, such as copying or renaming columns, with or without specific values to populate. It may include conditions for which providers the transformation should be applied to.
        Free Style: The ticket does not fit into any of the above categories, it may be a general request or a combination of different types of requests.
        Now categorize the following Jira ticket: {jira_desc}
    """
)

PARSE_COLUMN_TRANSFORMATION = PromptTemplate(
    input_variables=["jira", "provider_npi_column"],
    template="""
        You are a parser specializing in column transformation queries. Extract the exact details from the query.

        Query: {jira}
        
        Parse this query to identify:
        1. Source column(s): The column(s) data is being copied FROM or renamed FROM
        2. Target column(s): The column(s) data is being copied TO or renamed TO  
        3. New column name(s): The new name(s) for the target column(s)
        4. Values to populate: Specific values that should be populated in the new/renamed columns
        5. Provider NPIs: List of specific provider NPIs if mentioned
        6. Conditions: Any other filtering conditions
        7. Transformation type: "rename", "copy", "copy_and_rename", "rename_with_values", "copy_with_values", "combine"
        8. Multiple transformations: If multiple field transformations are mentioned
        9. Combine: If the request is to MERGE / COMBINE / CONCATENATE multiple rows
           into one by joining values from one or more columns with a separator
           (e.g. "combine 98-Pvd_Reg_Spl and 271-Specialty_Code with ~",
           "concatenate the specialty values with ~ when all other columns are identical",
           "collapse duplicate rows", "merge rows where everything else matches"),
           set transformation_type = "combine" and populate combine_config.
        
        The provider NPI column for this region is: {provider_npi_column}
        
        Provider NPI column names by region reference:
        - WA: '96-Pvd_NPI'
        - CO: '96-Pvd_NPI' 
        - GA: '96-Pvd_NPI'
        - HI: 'provnpi'
        - MAS: 'ProvNPI'
        - NCAL: '96-Pvd_NPI'
        - SCAL: '96-Pvd_NPI'
        - NW: 'Provider NPI'
        
        Rules:
        - Always preserve the exact format of column names including numbers, hyphens, and underscores
        - Extract provider NPIs as a list if mentioned, otherwise return null for that field
        - For rename operations, source_column and new_column_name should be populated, target_column should be null
        - For copy operations, source_column and target_column should be populated
        - For copy and rename, all three fields should be populated
        - If multiple transformations are mentioned, return them as arrays
        - Provider NPIs can be mentioned in various formats: numbers separated by commas, in brackets, after "for providers", etc.
        - Clean and normalize provider NPIs to remove any extra formatting
        - Extract potential values from parentheses like (Y, N, Null) or (5, 10, Null)
        - If values are specified, set transformation_type to include "_with_values"
        
        Return ONLY a JSON object with these fields:
        {{
            "transformation_type": "rename" | "copy" | "copy_and_rename" | "rename_with_values" | "copy_with_values" | "combine",
            "transformations": [
                {{
                    "source_column": "exact source column name",
                    "target_column": "exact target column name or null for rename", 
                    "new_column_name": "exact new column name",
                    "values": ["list", "of", "possible", "values"] or null
                }}
            ],
            "combine_config": {{
                "concat_cols": ["exact column name", "..."],
                "grouping_cols": ["exact column name", "..."] or null,
                "separator": "~",
                "drop_empty": true
            }} or null,
            "provider_npis": ["list", "of", "npis"] or null,
            "conditions": "any other conditions or null"
        }}

        Notes for combine_config:
        - concat_cols: the column(s) whose values will be joined into a single
          string. Required when transformation_type is "combine". Preserve the
          EXACT column name from the query.
        - grouping_cols: optional. The columns whose values must match for rows
          to be collapsed. If the query says "when all other columns are
          identical" / "when everything else matches" / does not specify, leave
          this null and the system will use "all columns except concat_cols".
        - separator: the join character. Default to "~" if not specified.
        - drop_empty: true to drop empty / null specialty values before joining.
        - When transformation_type is "combine", the "transformations" array can
          be left as []. Provider_npis and conditions still apply if mentioned.

        No explanations or additional text, just the JSON object.
        """
)

JIRA_DEFECT_Complex = PromptTemplate(
    input_variables=["jira_extract"],
    template="""
        You are an expert in analyzing software defect reports written by QA testers. Your task is to extract structured data requirements from the provided defect description.

        The input follows this format:
        "Summary: ... \n Description: ..."

        Each defect report refers to issues in provider data, such as null values, incorrect values, required replacements, or it's a scenario for a field. Testers may describe a scenario, expected vs. current values, example tables, or specific fields to fix.

        Your goal is to extract the following information from the Jira ticket:
        - Region: Identify the region mentioned in the ticket. Note that "KP" stands for Kaiser Permanente. For example, KPWA is WA region.
        - Column Field: Identify all the column fields mentioned such as the location identifier 159-car_sit_id, specialty Provider Regional Specialty, 98-Pvd_Reg_Spl, etc. 
        - Column field names varies by region, extract what is mentioned in the ticket.
        - provider_npi_column name: the name depends on the region 'WA': '96-Pvd_NPI', 'CO': '96-Pvd_NPI', 'GA': '96-Pvd_NPI','HI': 'provnpi', 'MAS': 'ProvNPI', 'NW' : "Provider NPI".
        - Scenarios: List the scenarios described in the ticket.
        - Extract the required or expected value(s) if mentioned
        - Include any example row(s) if described
        - Structure this data as a list of dictionaries, where each dictionary represents a row or record
        - If there are multiple scenarois for a column field, write down each scenarios as a seperate record. For example 
        [  
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "Add two specialties (e.g., Family Medicine ~ General Medicine)" }},
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "Add one specialty" }},
            {{ "Region": "CO", "96-Pvd_NPI": "", "98-Pvd_Reg_Spl": "If you see two locations, add one specialty at one location and a few more at the other ones." }},
            ...
        ]

        Rules:
        - Extract **only** from the content of the input. Do not infer beyond what's written.
        - **Ignore any Jira metadata or unrelated comments**
        - Format the output strictly as JSON:  
        A list of objects like this:  
        [  
            {{ "field1": "...", "field2": "...", ... }},  
            {{ "field1": "...", "field2": "...", ... }},
            ...
        ]
        Note: field1, field2... are just placeholders for this example; you can get only 1 field or multiple fileds. 
        - field are column names extracted from jira description, for example "98-Pvd_Reg_Spl", "Practice_Limits" etc.
        - Each dictionary must include all fields and scenarios referenced for that record.
       
        - If a value is missing, and not provided in the input, omit the key.
        - **DO NOT include** any markdown formatting like triple backticks (' ``` `) or language labels like ('json')
        - Output ONLY the JSON structure — no extra text, headers, or markdown.

        Input:
        {jira_extract}
    """
)


JIRA_DEFECT = PromptTemplate(
    input_variables=["jira_extract"],
    template="""
        You are an expert in analyzing software defect reports written by QA testers. Your task is to extract structured data requirements from the provided defect description.

        The input follows this format:
        "Summary: ... \n Description: ..."

        Each defect report refers to issues in provider data, such as null values, incorrect values, or required replacements. Testers may describe expected vs. current values, example tables, or specific fields to fix.

        Your goal is to:
        - Identify every field mentioned
        - Extract the required or expected value(s)
        - Include any example row(s) if described
        - Structure this data as a list of dictionaries, where each dictionary represents a row or record

        Rules:
        - Extract **only** from the content of the input. Do not infer beyond what's written.
        - **Ignore any Jira metadata or unrelated comments**
        - Format the output strictly as JSON:  
        A list of objects like this:  
        [  
            {{ "field1": "...", "field2": "...", ... }},  
            {{ "field1": "...", "field2": "...", ... }},
            ...
        ]
        Note: field1, field2... are just placeholders for this example; you can get only 1 field or multiple fileds. 
        - Each dictionary must include all fields referenced for that record.
        - If a value is missing, and not provided in the input, omit the key.
        - **DO NOT include** any markdown formatting like triple backticks (' ``` `) or language labels like ('json')
        - Output ONLY the JSON structure — no extra text, headers, or markdown.

        Input:
        {jira_extract}
    """
)
