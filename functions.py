import json
import pandas as pd



""" FINAL FUNCTION to convert .json tulipa schemas into empty dataframes"""

def load_templates(json_file='input-schemas-v0.22.0.json'):
    with open(json_file,'r') as f:
        tulipa_json = json.load(f)

    type_map = {
        "VARCHAR": "object",
        "DOUBLE": "float64",
        "INTEGER": "int64",
        "BOOLEAN": "bool",
        "TIMESTAMP": "datetime64[ns]"}
    templates = {}
    for table_name, table_schema in tulipa_json.items():
        columns = []
        dtypes = {}
        
        for column_name, attributes in table_schema.items():
            json_type = attributes.get("type", "VARCHAR")
            pd_type = type_map.get(json_type, "object")    
            columns.append(column_name)
            dtypes[column_name] = pd_type
    
        template_dataframe = pd.DataFrame({col: pd.Series(dtype=dtypes[col]) for col in columns})
        templates[table_name] = template_dataframe
    return templates

#templates = load_templates('input-schemas.json')                #Check if function works
#print(templates['asset'].head())


