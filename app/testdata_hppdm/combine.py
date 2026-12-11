import pandas as pd

# Read the pipe-delimited file, force NPI column to integer (no decimal)
df = pd.read_csv(r"C:\Users\Y768745\OneDrive - Kaiser Permanente\Documents\HPPDM-TestData\NV_NPDM_20260305123456_PROVIDER_TRIGGER.txt", 
                 sep='|',
                 dtype=str)

print(f"Original rows: {len(df)}")
print(f"Total columns: {len(df.columns)}")

# Define the specialty columns that need to be concatenated
df.columns = df.columns.str.strip()
specialty_cols = ['98-Pvd_Reg_Spl', '271-Specialty_Code']

# Get all columns except the specialty columns for grouping
grouping_cols = [col for col in df.columns if col not in specialty_cols]

# Build a single normalized key from all grouping columns (avoids DataFrame fragmentation)
norm = df[grouping_cols].astype(str).apply(lambda x: x.str.lower())
df = df.copy()  # defragment before adding key column
df['_group_key'] = norm.agg('||'.join, axis=1)

# Define aggregation function: concatenate specialty values with ~
def concat_with_tilde(series):
    values = [str(v) for v in series if pd.notna(v) and str(v).strip() and str(v).lower() != 'nan']
    return '~'.join(values) if values else ''

# Build aggregation dictionary
agg_dict = {col: 'first' for col in grouping_cols}
agg_dict.update({col: concat_with_tilde for col in specialty_cols})

# Group by single key and aggregate
result_df = df.groupby('_group_key', as_index=False, sort=False).agg(agg_dict)

# Keep only original columns in the exact original order
original_col_order = [col for col in df.columns if col in grouping_cols + specialty_cols]
result_df = result_df[original_col_order].drop_duplicates()


# Ensure 96-Pvd_NPI is integer (no .0)
if '96-Pvd_NPI' in result_df.columns:
    result_df['96-Pvd_NPI'] = result_df['96-Pvd_NPI'].astype('Int64')

output_path = r"C:\Users\Y768745\OneDrive - Kaiser Permanente\Documents\HPPDM-TestData\NV_NPDM_20260305123456_PROVIDER_TRIGGER_combined.txt"
result_df.to_csv(output_path, index=False, sep='|')

print(f"Combined rows: {len(result_df)}")
print(f"Rows removed by combining: {len(df) - len(result_df)}")
print(f"Output saved to: {output_path}")

# Verify merged rows were written correctly by re-reading the file
verify_df = pd.read_csv(output_path, sep='|', dtype={'96-Pvd_NPI': 'Int64'})
merged_sample = verify_df[
    verify_df['271-Specialty_Code'].str.contains('~', na=False)
][['96-Pvd_NPI', '98-Pvd_Reg_Spl', '271-Specialty_Code']].head(20)

print(f"\nSample of merged rows from output file ({len(merged_sample)} shown):")
pd.set_option('display.max_colwidth', None)
print(merged_sample.to_string(index=False))
