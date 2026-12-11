"""
Data transformation utility functions for healthcare provider test data.

This module provides functions for:
- Applying AI-based conditional filtering to DataFrames
- Batch transformation of data columns
- Value generation for specific columns
- LLM-based data filtering and transformation

All functions support memory-efficient batch processing and include
comprehensive error handling.
"""

import gc
import logging
import re
import json
import polars as pl
import numpy as np
from typing import Optional, List, Dict, Any

from app.testdata_hppdm.memory_utils import track_memory_usage

# Create logger for transformation operations
logger = logging.getLogger(__name__)


def _is_polars_dataframe(data) -> bool:
    return isinstance(data, pl.DataFrame)


def _mask_to_polars_bool_series(mask, row_count: int) -> pl.Series:
    if isinstance(mask, pl.Series):
        values = mask.cast(pl.Boolean).to_list()
    elif isinstance(mask, np.ndarray):
        values = mask.astype(bool).tolist()
    elif isinstance(mask, list):
        values = [bool(item) for item in mask]
    else:
        raise ValueError(f"Unsupported mask type for Polars transformation: {type(mask)}")

    if len(values) != row_count:
        raise ValueError(f"Mask length {len(values)} does not match row count {row_count}")

    return pl.Series("__mask__", values)


def _apply_conditions_with_ai(data, conditions_str, llm=None):
    """
    Generate Python code with AI to filter dataframe based on conditions.
    Returns the code expression string instead of the evaluated mask.
    """
    # Use the provided LLM or fall back to global one
    ai_model = llm or globals().get('llm')
    if not ai_model:
        raise ValueError("No LLM instance provided and no global LLM found")
    
    # Create prompt for code generation
    condition_prompt = """
    You are an expert in translating natural language conditions into Python code.
    
    I have a pandas DataFrame with the following columns:
    {columns}
    
    I want to filter the DataFrame based on this condition:
    "{condition}"
    
    Please translate this condition into valid Python code that can be used with DataFrame filtering.
    Respond with ONLY the Python code expression, nothing else.
    Use standard pandas syntax like data['column'] == 'value' and combine conditions with & and |.
    Your code MUST return a pandas Series with boolean dtype.
    
    EXTREMELY IMPORTANT: DO NOT INTERPRET NAME OF THE COLUMN use the names as exact as it's mentioned in the conditions

    Examples:
    Input: "where age > 30"
    Output: data['age'] > 30
    
    Input: "where name contains 'Smith' and (age > 30 or status is not null)"
    Output: data['name'].str.contains('Smith', na=False) & ((data['age'] > 30) | (~data['status'].isna()))
    """
    
    # Format the prompt with DataFrame info and condition
    columns = data.columns if isinstance(data.columns, list) else data.columns.tolist()
    columns_str = ", ".join(columns)
    prompt_text = condition_prompt.format(
        columns=columns_str,
        condition=conditions_str
    )
    
    # Query the LLM (async)
    if hasattr(ai_model, 'invoke'):
        code_expression = ai_model.invoke(prompt_text)
        
        # Handle different response types
        if hasattr(code_expression, 'content'):
            code_expression = code_expression.content
        elif isinstance(code_expression, dict) and 'content' in code_expression:
            code_expression = code_expression['content']
        elif not isinstance(code_expression, str):
            code_expression = str(code_expression)
    else:
        raise ValueError("LLM does not have invoke method")
    
    # Clean up the generated code
    if code_expression.startswith('```python'):
        code_expression = code_expression.replace('```python', '').replace('```', '').strip()
    if code_expression.endswith('```'):
        code_expression = code_expression.replace('```', '').strip()
    
    print(f"Generated filtering code: {code_expression}")
    
    # Return the code expression string directly instead of evaluating it
    return code_expression


def apply_conditions_to_data(data, conditions_str, llm=None):
    """
    Apply conditions to a DataFrame and return filtered data.
    
    Args:
        data: pandas DataFrame to filter
        conditions_str: String containing the conditions in natural language
        llm: LLM instance to use (defaults to global llm)
        
    Returns:
        Filtered DataFrame that meets the conditions
    """
    if not _is_polars_dataframe(data):
        logger.warning("apply_conditions_to_data expects a Polars DataFrame; returning input unchanged")
        return data

    # If no conditions provided, return all data
    if not conditions_str or not isinstance(conditions_str, str):
        return data
    
    try:
        # Get the code expression string from AI
        mask = _apply_conditions_with_ai(data, conditions_str, llm)
        print(f"Successfully got mask from AI: {mask}")
        # Set up safe evaluation environment
        safe_globals = {
            'data': data,
            'pl': pl,
            're': re,
            'np': np
        }
        
        # Evaluate the code expression 
        try:
            print(f"Evaluating mask expression: {mask}")
            filter_mask = eval(mask, safe_globals)

            if isinstance(filter_mask, pl.Expr):
                filtered_data = data.filter(filter_mask)
            elif isinstance(filter_mask, pl.Series):
                mask_series = _mask_to_polars_bool_series(filter_mask, data.height)
                filtered_data = data.filter(mask_series)
            elif isinstance(filter_mask, (np.ndarray, list)):
                mask_series = _mask_to_polars_bool_series(filter_mask, data.height)
                filtered_data = data.filter(mask_series)
            else:
                raise ValueError(f"Unsupported filter mask type: {type(filter_mask)}")

            print(f"Filtered data {filtered_data.height} rows vs original {data.height} rows")
            return filtered_data
            
        except Exception as eval_error:
            print(f"Error evaluating filter expression: {str(eval_error)}")
            logger.error(f"Error evaluating filter expression '{mask}': {str(eval_error)}")
            # Return original data on evaluation error
            return data
        
    except Exception as ai_error:
        # Log the error and fall back to simple LLM approach
        logger.warning(f"AI code generation failed: {str(ai_error)}. Falling back to direct LLM filtering.")
        
        try:
            # Fall back to simple LLM approach - direct row selection
            filtered_data = _apply_conditions_with_simple_llm(data, conditions_str, llm)
            
            print(f"Simple LLM filtering produced {filtered_data.height} rows from {data.height} original rows")
            return filtered_data
            
        except Exception as simple_error:
            # If both approaches fail, log and return all data
            logger.error(f"Both filtering approaches failed. AI error: {str(ai_error)}, Simple LLM error: {str(simple_error)}")
            return data


def _apply_conditions_with_simple_llm(data, conditions_str, llm=None):
    """
    Use LLM to directly filter dataframe by showing it sample rows and asking which to keep
    """
    # Use the provided LLM or fall back to global one
    ai_model = llm or globals().get('llm')
    if not ai_model:
        raise ValueError("No LLM instance provided and no global LLM found")
    
    # Sample the DataFrame for analysis (max 50 rows to avoid context limit)
    max_sample_rows = min(50, data.height)
    data_with_index = data.with_row_index("__row_index__")
    sampled_data = data_with_index.sample(n=max_sample_rows, seed=42) if data.height > max_sample_rows else data_with_index
    
    # Convert to a format the LLM can process
    sample_records = sampled_data.drop("__row_index__").to_dicts()
    sample_json = json.dumps(sample_records, indent=2, default=str)
    
    # Create prompt for LLM
    prompt = f"""
    You are an expert data analyst helping filter a dataset according to specific conditions.
    
    I have a dataset with these columns: {', '.join(data.columns)}
    
    Here is a sample of {sampled_data.height} rows from my dataset:
    {sample_json}
    
    I need to filter this dataset to include ONLY rows that meet this condition:
    "{conditions_str}"
    
    Please analyze each row and tell me which ones meet the condition.
    Return only a JSON list of the row indices (0-based) that should be KEPT.
    Format your response as a Python list like this: [0, 2, 5]
    
    If all rows should be kept, respond with "all".
    If no rows meet the condition, respond with [].
    
    Don't include any explanations in your response, just the list of indices.
    """
    
    
    # Query the LLM (async)
    try:
        if hasattr(ai_model, 'invoke'):
            response = ai_model.invoke(prompt)
            
            # Handle different response types
            if hasattr(response, 'content'):
                response_text = response.content
            elif isinstance(response, dict) and 'content' in response:
                response_text = response['content']
            else:
                response_text = str(response)
        else:
            raise ValueError("LLM does not have invoke method")
        
        # Clean up the response
        response_text = response_text.strip()
        
        # Handle "all" response
        if response_text.lower() == "all":
            return data
        
        # Parse the indices
        try:
            # Remove any markdown code blocks
            if response_text.startswith('```'):
                response_text = response_text.split('```')[1]
                if response_text.startswith('json') or response_text.startswith('python'):
                    response_text = response_text[4:].strip()
            
            # Parse JSON
            indices_to_keep = json.loads(response_text)
            
            if not indices_to_keep:
                # Empty list - no rows match
                logger.warning("LLM returned empty list - no rows match the condition")
                return data.head(0)
            
            # Since we sampled the data, we need to map back to original indices
            if data.height > max_sample_rows:
                # Get the original indices from the sample
                original_indices = sampled_data.get_column("__row_index__").to_list()
                
                # Map the LLM's indices (0-based on sample) to original DataFrame indices
                actual_indices = [original_indices[i] for i in indices_to_keep if i < len(original_indices)]
                
                # Now we need to find ALL rows that match the same pattern
                # For now, just return the matching sampled rows
                return data_with_index.filter(pl.col("__row_index__").is_in(actual_indices)).drop("__row_index__")
            else:
                # No sampling was done, use indices directly
                all_indices = sampled_data.get_column("__row_index__").to_list()
                actual_indices = [all_indices[i] for i in indices_to_keep if i < len(all_indices)]
                return data_with_index.filter(pl.col("__row_index__").is_in(actual_indices)).drop("__row_index__")
                
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse LLM response as JSON: {response_text}")
            logger.error(f"JSON decode error: {str(e)}")
            raise ValueError(f"LLM response could not be parsed as JSON: {response_text}")
           
            return data
            
    except Exception as e:
        logger.error(f"Error in simple LLM filtering: {str(e)}")
        raise ValueError(f"Error using LLM for simple filtering: {str(e)}")


def apply_transformation_to_batch(batch_data, source_column, target_column=None, new_column_name=None, mask=None, transformations=None):
    """
    Apply transformation(s) to a batch of data, optionally with a mask for specific rows.
    Now supports both single transformation (legacy), multiple transformations, and value generation.
    
    Args:
        batch_data: DataFrame to transform (modified in-place)
        source_column: Single source column name (for backward compatibility)
        target_column: Single target column name (for backward compatibility)
        new_column_name: Single new column name (for backward compatibility)
        mask: Optional boolean mask for specific rows
        transformations: List of transformation dictionaries for multiple transformations
                        Format: [{"source_column": "...", "target_column": "...", "new_column_name": "...", "values": [...]}]
    
    Returns:
        Transformed DataFrame (same object, modified in-place)
    """
    # Work with the original DataFrame to save memory - no copy needed
    is_polars = _is_polars_dataframe(batch_data)
    
    # Handle multiple transformations (new functionality)
    if transformations:
        for transformation in transformations:
            trans_source = transformation.get("source_column")
            trans_target = transformation.get("target_column")
            trans_new_name = transformation.get("new_column_name")
            trans_values = transformation.get("values")
            
            if not trans_source:
                continue
                
            if trans_source not in batch_data.columns:
                print(f"Warning: Source column '{trans_source}' not found in dataset")
                continue
            
            # Apply single transformation logic for each transformation
            if mask is None:
                # Transform all rows
                if trans_target:
                    # Copy operation
                    if is_polars:
                        batch_data = batch_data.with_columns(pl.col(trans_source).alias(trans_target))
                    else:
                        batch_data[trans_target] = batch_data[trans_source]
                    target_col = trans_target
                    if trans_new_name and trans_target != trans_new_name:
                        if is_polars:
                            batch_data = batch_data.rename({trans_target: trans_new_name})
                        else:
                            batch_data.rename(columns={trans_target: trans_new_name}, inplace=True)
                        target_col = trans_new_name
                elif trans_new_name:
                    # Rename operation
                    if is_polars:
                        batch_data = batch_data.rename({trans_source: trans_new_name})
                    else:
                        batch_data.rename(columns={trans_source: trans_new_name}, inplace=True)
                    target_col = trans_new_name
                else:
                    print(f"Warning: No target or new column name specified for {trans_source}")
                    continue
                
                # Apply value generation if specified
                if trans_values and len(trans_values) > 0:
                    batch_data = _apply_value_generation(batch_data, target_col, trans_values)
                    
            else:
                # Transform only masked rows
                mask_series = _mask_to_polars_bool_series(mask, len(batch_data)) if is_polars else mask
                if trans_target:
                    # Copy operation for masked rows
                    if is_polars:
                        if trans_target not in batch_data.columns:
                            batch_data = batch_data.with_columns(pl.col(trans_source).alias(trans_target))
                        batch_data = batch_data.with_columns(
                            pl.when(mask_series)
                            .then(pl.col(trans_source))
                            .otherwise(pl.col(trans_target))
                            .alias(trans_target)
                        )
                    else:
                        if trans_target not in batch_data.columns:
                            batch_data[trans_target] = batch_data[trans_source]
                        batch_data.loc[mask, trans_target] = batch_data.loc[mask, trans_source]
                    target_col = trans_target
                    if trans_new_name and trans_target != trans_new_name:
                        if is_polars:
                            batch_data = batch_data.rename({trans_target: trans_new_name})
                        else:
                            batch_data.rename(columns={trans_target: trans_new_name}, inplace=True)
                        target_col = trans_new_name
                elif trans_new_name:
                    # For rename with mask, we need to create new column first
                    if is_polars:
                        if trans_new_name not in batch_data.columns:
                            batch_data = batch_data.with_columns(pl.col(trans_source).alias(trans_new_name))
                        batch_data = batch_data.with_columns(
                            pl.when(mask_series)
                            .then(pl.col(trans_source))
                            .otherwise(pl.col(trans_new_name))
                            .alias(trans_new_name)
                        )
                    else:
                        if trans_new_name not in batch_data.columns:
                            batch_data[trans_new_name] = batch_data[trans_source]
                        batch_data.loc[mask, trans_new_name] = batch_data.loc[mask, trans_source]
                    target_col = trans_new_name
                else:
                    print(f"Warning: No target or new column name specified for {trans_source}")
                    continue
                
                # Apply value generation to masked rows if specified
                if trans_values and len(trans_values) > 0:
                    batch_data = _apply_value_generation(batch_data, target_col, trans_values, mask)
        
        return batch_data
    
    # Handle single transformation (legacy functionality)
    if not source_column:
        raise ValueError("source_column is required for single transformation")
        
    if source_column not in batch_data.columns:
        raise ValueError(f"Source column '{source_column}' not found in dataset")
    
    if mask is None:
        # Transform all rows
        if target_column:
            if is_polars:
                batch_data = batch_data.with_columns(pl.col(source_column).alias(target_column))
            else:
                batch_data[target_column] = batch_data[source_column]
            if new_column_name:
                if is_polars:
                    batch_data = batch_data.rename({target_column: new_column_name})
                else:
                    batch_data.rename(columns={target_column: new_column_name}, inplace=True)
        else:
            if is_polars:
                batch_data = batch_data.with_columns(pl.col(source_column).alias(new_column_name))
            else:
                batch_data[new_column_name] = batch_data[source_column]
    else:
        # Transform only masked rows
        mask_series = _mask_to_polars_bool_series(mask, len(batch_data)) if is_polars else mask
        if target_column:
            # Initialize target column if it doesn't exist
            if is_polars:
                if target_column not in batch_data.columns:
                    batch_data = batch_data.with_columns(pl.col(source_column).alias(target_column))
                batch_data = batch_data.with_columns(
                    pl.when(mask_series)
                    .then(pl.col(source_column))
                    .otherwise(pl.col(target_column))
                    .alias(target_column)
                )
            else:
                if target_column not in batch_data.columns:
                    batch_data[target_column] = batch_data[source_column]
                # Only update masked rows
                batch_data.loc[mask, target_column] = batch_data.loc[mask, source_column]
            if new_column_name:
                if is_polars:
                    batch_data = batch_data.rename({target_column: new_column_name})
                else:
                    batch_data.rename(columns={target_column: new_column_name}, inplace=True)
        else:
            # Initialize new column if it doesn't exist
            if is_polars:
                if new_column_name not in batch_data.columns:
                    batch_data = batch_data.with_columns(pl.col(source_column).alias(new_column_name))
                batch_data = batch_data.with_columns(
                    pl.when(mask_series)
                    .then(pl.col(source_column))
                    .otherwise(pl.col(new_column_name))
                    .alias(new_column_name)
                )
            else:
                if new_column_name not in batch_data.columns:
                    batch_data[new_column_name] = batch_data[source_column]
                # Only update masked rows
                batch_data.loc[mask, new_column_name] = batch_data.loc[mask, source_column]
    
    return batch_data


def _apply_value_generation(batch_data, column_name, values, mask=None):
    """
    Apply value generation to a specific column using pandas capabilities.
    
    Args:
        batch_data: DataFrame to modify
        column_name: Name of the column to populate with values
        values: List of possible values to randomly assign
        mask: Optional boolean mask for specific rows
        
    Returns:
        Modified DataFrame
    """
    
    # Clean the values list - handle 'Null' and convert to appropriate types
    clean_values = []
    for val in values:
        if isinstance(val, str):
            if val.lower() in ['null', 'none', '']:
                clean_values.append(None)
            elif val.isdigit():
                clean_values.append(int(val))
            else:
                clean_values.append(val)
        else:
            clean_values.append(val)
    
    track_memory_usage(f"Before value generation")
    print(f"Applying value generation to column '{column_name}' with values: {clean_values}")  
    
    is_polars = _is_polars_dataframe(batch_data)

    if mask is None:
        # Apply to all rows
        num_rows = len(batch_data)
        generated_values = np.random.choice(clean_values, size=num_rows)
        if is_polars:
            batch_data = batch_data.with_columns(pl.Series(column_name, generated_values.tolist()))
        else:
            batch_data[column_name] = generated_values
        del generated_values  # Explicitly clean up temporary array
    else:
        # Apply only to masked rows
        if is_polars:
            mask_series = _mask_to_polars_bool_series(mask, len(batch_data))
            mask_values = mask_series.to_list()
            num_masked_rows = sum(mask_values)
        else:
            num_masked_rows = mask.sum()

        if num_masked_rows > 0:
            generated_values = np.random.choice(clean_values, size=num_masked_rows)
            if is_polars:
                if column_name in batch_data.columns:
                    current_values = batch_data.get_column(column_name).to_list()
                else:
                    current_values = [None] * len(batch_data)

                generated_index = 0
                for row_index, include_row in enumerate(mask_values):
                    if include_row:
                        current_values[row_index] = generated_values[generated_index]
                        generated_index += 1

                batch_data = batch_data.with_columns(pl.Series(column_name, current_values))
            else:
                batch_data.loc[mask, column_name] = generated_values
            del generated_values  # Explicitly clean up temporary array

    track_memory_usage(f"After value generation")        
    
    return batch_data
