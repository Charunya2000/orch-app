import pandas as pd
import json
from pandas._libs.tslibs.nattype import NaTType
from datetime import datetime, date

def clean_value_for_json(value):
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    elif isinstance(value, NaTType):
        return None
    elif pd.isna(value):
        return None
    else:
        return value
    
def clean_dataframe_for_json(df: pd.DataFrame) -> pd.DataFrame:
    df = df.ffill()  # Handle merged rows by forward-filling
    df = df.where(pd.notnull(df), None)  # Replace any remaining NaN/NaT with None
    df = df.map(clean_value_for_json)  # Clean Timestamps, NaT, etc.
    return df


def convert_excel_to_json(file):
    df_dict = pd.read_excel(file, sheet_name=None, engine='openpyxl')

    result = {}

    for sheet_name, df in df_dict.items():
        clean_df = clean_dataframe_for_json(df)
        result[sheet_name] = clean_df.to_dict(orient='records')

    json_data = json.dumps(result, indent=4)

    return json_data


def flatten_grouped_json(grouped_json: dict) -> list:
    flattened = []

    for sheet_name, records in grouped_json.items():
        for record in records:
            if isinstance(record, dict):
                record_with_sheet = {"sheet_name": sheet_name, **record}
                flattened.append(record_with_sheet)
    
    return flattened

def extract_identifier_tags(flat_json):

    field_map = {
        "Epic #": "Epic",
        "Story #": "Story",
        "Test case #": "TestCase"
    }

    for item in flat_json:
        item["identifiers"] = []
        for field_name, type_name in field_map.items():
            if field_name in item and item[field_name]:
                item["identifiers"].append({
                    "type": type_name,
                    "id": item[field_name]
                })

    return flat_json

    

def process_excel(file, document_name, document_type, smartnote_id):
    #output = 'app/dmss/data/output.json'
    
    excel_json = convert_excel_to_json(file)
    grouped_json = json.loads(excel_json)
    flat_json = flatten_grouped_json(grouped_json)
    for item in flat_json:
        item['document_name'] = document_name
        item['smartnote_id'] = smartnote_id
        item['document_type'] = document_type
    
    flat_json = extract_identifier_tags(flat_json)

    #with open(output, 'w') as f:
    #    json.dump(flat_json, f, indent=4)
    return flat_json


    
