import io
from pptx import Presentation
from typing import List

def process_pptx(file_data: bytes) -> List[str]:
    """
    Extract text content from a PowerPoint presentation, returning a list of strings (one per slide).
    
    Args:
        file_data: Bytes data from file.read() in FastAPI
        filename: Optional name of the file
        smartnote_id: Optional ID for tracking
    
    Returns:
        List[str]: List of text content, one string per slide
    """
    # Convert bytes to BytesIO for python-pptx
    file_bytes = io.BytesIO(file_data)
    
    # Load the presentation
    prs = Presentation(file_bytes)
    
    # List to store text from each slide
    slide_texts = []
    
    # Process each slide
    for slide in prs.slides:
        slide_text = []
        
        # Extract text from all shapes in the slide
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                slide_text.append(shape.text.strip())
        
        # Extract text from tables
        for shape in slide.shapes:
            if shape.has_table:
                for row in shape.table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells)
                    if row_text.strip():
                        slide_text.append(row_text)
        
        # Join all text from this slide and add to the results
        if slide_text:
            slide_texts.append("\n".join(slide_text))
        else:
            slide_texts.append("")  # Empty string for slides with no text
    
    return slide_texts
