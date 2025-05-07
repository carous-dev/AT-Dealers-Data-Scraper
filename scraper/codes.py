import csv

# export_postcodes.py

postcodes = []

# Read postcodes from the CSV file
with open('codes.csv', mode='r', encoding='utf-8') as file:
    reader = csv.reader(file)
    for row in reader:
        if row:  # Ensure the row is not empty
            postcodes.append(row[0])

def get_postcodes():
    """Returns the list of postcodes."""
    return postcodes
