# Utility functions

def save_to_csv(dealers, filename='output/dealers.csv'):
    import pandas as pd
    import os
    os.makedirs('output', exist_ok=True)
    df = pd.DataFrame(dealers)
    df.to_csv(filename, index=False)
    print(f"Saved {len(dealers)} dealers to {filename}")
