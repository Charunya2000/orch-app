from fastapi import APIRouter
from pydantic import BaseModel
from fastapi.responses import StreamingResponse

from app.dmss.export_excel import markdown_to_excel

export_excel_api = APIRouter()

class MarkdownInput(BaseModel):
    response: str
    sheet_name: str


@export_excel_api.post("/download-excel")
async def download_excel(data: MarkdownInput):

    excel_io = markdown_to_excel(data.response, data.sheet_name)
    return StreamingResponse(
        excel_io,
        media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{data.sheet_name}.xlsx"'}
    )
