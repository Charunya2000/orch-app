from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional, Dict, Any, List, Union
from datetime import date, datetime
from decimal import Decimal

import polars as pl

from app.config import Config
from app.testdata_hppdm.sql_utils import query_sql_server as shared_query_sql_server

gendata_router = APIRouter()
global_config = Config()

class SQLQueryRequest(BaseModel):
    db_database: str
    query: str
    params: Optional[Union[List[Any], Dict[str, Any]]] = None


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, Decimal):
        return float(value)

    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]

    return str(value)


def _normalize_params(params: Optional[Union[List[Any], Dict[str, Any]]]) -> Optional[tuple]:
    if params is None:
        return None

    if isinstance(params, list):
        return tuple(params)

    if isinstance(params, dict):
        if not params:
            return None
        if all(str(key).isdigit() for key in params.keys()):
            ordered_keys = sorted(params.keys(), key=lambda key: int(str(key)))
            return tuple(params[key] for key in ordered_keys)
        return tuple(params.values())

    raise ValueError("params must be a list or object")

@gendata_router.post("/query-sql-server")
async def query_sql_server_endpoint(request: SQLQueryRequest):
    """
    Endpoint to execute a SQL Server query and return results as JSON.
    Credentials are determined based on the database name.
    """
    # You can expand this mapping as needed
    db_credentials = {
        "EPDM": {
            "db_server": global_config.EPDM_SERVER,
            "db_username": global_config.EPDM_USERNAME,
            "db_password": global_config.EPDM_PASSWORD,
            "db_database": global_config.EPDM_DATABASE,
        },
        "EPDM_SITPDS": {
            "db_server": global_config.EPDM_SERVER_sitpds,
            "db_username": global_config.EPDM_USERNAME_sitpds,
            "db_password": global_config.EPDM_PASSWORD_sitpds,
            "db_database": global_config.EPDM_DATABASE_sitpds,
        },
        "EPDM_UATPDM": {
            "db_server": global_config.EPDM_SERVER_uatpdm,
            "db_username": global_config.EPDM_USERNAME_uatpdm,
            "db_password": global_config.EPDM_PASSWORD_uatpdm,
            "db_database": global_config.EPDM_DATABASE_uatpdm,
        },
        "EPDM_SITPDM": {
            "db_server": global_config.EPDM_SERVER_sitpdm,
            "db_username": global_config.EPDM_USERNAME_sitpdm,
            "db_password": global_config.EPDM_PASSWORD_sitpdm,
            "db_database": global_config.EPDM_DATABASE_sitpdm,
        }

    }

    creds = db_credentials.get(request.db_database.upper())
    if not creds:
        print(f"No credentials found for database '{request.db_database}'")
        raise HTTPException(status_code=400, detail=f"No credentials found for database '{request.db_database}'")

    if not creds.get("db_server") or not creds.get("db_database") or not creds.get("db_username") or not creds.get("db_password"):
        raise HTTPException(
            status_code=500,
                detail=_json_safe({
                "error": "Database credentials are incomplete in runtime config",
                "db_key": request.db_database.upper(),
                "server": creds.get("db_server") or "",
                "database": creds.get("db_database") or "",
                "username": creds.get("db_username") or "",
                "password_length": len(creds.get("db_password") or "")
                })
        )


    try:
        normalized_params = _normalize_params(request.params)

        print(
            f"Attempting connection: DB_KEY={request.db_database.upper()}, "
            f"SERVER={creds['db_server']}, DATABASE={creds['db_database']}, "
            f"UID={creds['db_username']}, PWD_LEN={len(creds.get('db_password') or '')}"
        )
        df = await shared_query_sql_server(
            db_server=creds["db_server"],
            db_database=creds["db_database"],
            db_username=creds["db_username"],
            db_password=creds["db_password"],
            query=request.query,
            params=normalized_params,
            return_format="polars"
        )
        if isinstance(df, dict) and "error" in df:
            print(f"Query error: {df['error']}")  # Print error details
            raise HTTPException(
                status_code=500,
                detail=_json_safe({
                    "error": df["error"],
                    "db_key": request.db_database.upper(),
                    "server": creds["db_server"],
                    "database": creds["db_database"],
                    "username": creds["db_username"],
                    "password_length": len(creds.get("db_password") or "")
                })
            )

        if not isinstance(df, pl.DataFrame):
            try:
                df = pl.DataFrame(df)
            except Exception as conversion_error:
                raise HTTPException(
                    status_code=500,
                    detail=_json_safe({
                        "error": f"SQL query did not return a DataFrame-compatible result: {str(conversion_error)}",
                        "db_key": request.db_database.upper(),
                        "server": creds["db_server"],
                        "database": creds["db_database"],
                        "username": creds["db_username"]
                    })
                )

        # Convert DataFrame to JSON
        print("Query successful")
        return {
            "dataframe": {
                "columns": df.columns,
                "data": _json_safe(df.to_dicts())
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        print(f"Exception in endpoint: {str(e)}")  # Print full exception details
        raise HTTPException(
            status_code=500,
            detail=_json_safe({
                "error": str(e),
                "db_key": request.db_database.upper(),
                "server": creds.get("db_server") if creds else None,
                "database": creds.get("db_database") if creds else None,
                "username": creds.get("db_username") if creds else None,
                "password_length": len(creds.get("db_password") or "") if creds else None
            })
        )
