from mcp.server.fastmcp import FastMCP
from typing import Union, List

# Initialize MCP with a name
mcp = FastMCP("MathTools")

@mcp.tool()
def add(a: Union[int, float], b: Union[int, float]) -> Union[int, float]:
    """
    Add two numbers together.
    
    Args:
        a (Union[int, float]): First number.
        b (Union[int, float]): Second number.
    
    Returns:
        Union[int, float]: The sum of a and b.
    """
    return a + b

@mcp.tool()
def subtract(a: Union[int, float], b: Union[int, float]) -> Union[int, float]:
    """
    Subtract the second number from the first.
    
    Args:
        a (Union[int, float]): Number to subtract from.
        b (Union[int, float]): Number to subtract.
    
    Returns:
        Union[int, float]: The difference between a and b.
    """
    return a - b

@mcp.tool()
def multiply(a: Union[int, float], b: Union[int, float]) -> Union[int, float]:
    """
    Multiply two numbers together.
    
    Args:
        a (Union[int, float]): First number.
        b (Union[int, float]): Second number.
    
    Returns:
        Union[int, float]: The product of a and b.
    """
    return a * b

@mcp.tool()
def divide(a: Union[int, float], b: Union[int, float]) -> Union[int, float]:
    """
    Divide the first number by the second.
    
    Args:
        a (Union[int, float]): Numerator.
        b (Union[int, float]): Denominator.
    
    Returns:
        Union[int, float]: The quotient of a divided by b.
        
    Raises:
        ValueError: If b is zero.
    """
    if b == 0:
        raise ValueError("Cannot divide by zero")
    return a / b

@mcp.tool()
def calculate_bmi(weight_kg: float, height_m: float) -> float:
    """
    Calculate Body Mass Index (BMI) given weight and height.
    
    Args:
        weight_kg (float): Weight in kilograms.
        height_m (float): Height in meters.
    
    Returns:
        float: BMI value (weight_kg / height_m²).
    """
    if height_m <= 0:
        raise ValueError("Height must be greater than zero")
    return weight_kg / (height_m * height_m)

# Example usage
if __name__ == "__main__":
    mcp.run(transport="stdio")
