import pandas as pd
import traceback, getpass
from arp_tables.get_arp_table import get_arp_table
from config.config import list_devices
from concurrent.futures import ThreadPoolExecutor, as_completed

def get_pandas_arp_table():
    arp_tables = []

    user = input('Input username: ')
    password = getpass.getpass('Input password: ')

    with ThreadPoolExecutor(max_workers=8) as executor:
        future_list = [executor.submit(get_arp_table, list_devices[device], user ,password) for device in list_devices.keys()]

        for future in as_completed(future_list):
            try:
                arp_records = future.result()
                if arp_records is not None and len(arp_records) > 0:
                    arp_tables += arp_records
            except Exception:
                traceback.print_exc()

    if len(arp_tables) == 0:
        return None
    try:
        combined_arp_table = pd.DataFrame(arp_tables).drop_duplicates(subset=['Address', 'MAC_Address', 'Interface'])
        print(f"Shape arp table : {combined_arp_table.shape}")
        return combined_arp_table
    except Exception:
        return None



def get_combined_arp_table():

    print('\nGet combined arp table\n')
    combined_arp_table = get_pandas_arp_table()
    if combined_arp_table is None:
        print('\nArp table is empty\n')

    combined_arp_table.to_excel('tables/combined_arp_table.xlsx', index=False)


if __name__ == '__main__':
    get_combined_arp_table()
