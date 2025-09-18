import pandas as pd
from getpass import getpass
from config.config import list_devices
from concurrent.futures import ThreadPoolExecutor, as_completed
import paramiko
import re
import io
from datetime import datetime
import logging



logging.basicConfig(
    level=logging.INFO,  
    format="%(asctime)s [%(levelname)s] %(message)s",
)






def get_df_interfaces(ip_address, user, password):
    logging.info("Connect to device %s", ip_address)
    
    is_exp = False
    
    description_output = None
    status_output = None

    try:
        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            ssh.connect(ip_address, username=user, password=password, timeout=15)
            try:
                stdin, stdout, stderr = ssh.exec_command('show int description')
                description_output = stdout.read().decode('utf-8')
                
                stdin, stdout, stderr = ssh.exec_command('show int status')
                status_output = stdout.read().decode('utf-8')
            except Exception as exp_2:
                is_exp = True
                logging.error("%s: throws exception - %s", ip_address, exp_2)
        except Exception as exp:
            is_exp = True
            logging.error("%s: Cannot connect - %s", ip_address, exp)
        finally:
            ssh.close()
    except Exception as exp_1:
        is_exp = True
        logging.error("%s: throws exception - %s", ip_address, exp_1)

    if not is_exp and status_output is not None and description_output is not None:
        tables_descr = re.split(r"-{10,}", description_output.strip())
        tables_descr = [t.strip() for t in tables_descr if t.strip()]


        df_descr = pd.DataFrame(columns=["Port", "Description"])

        for i in range(0, len(tables_descr), 2):
            if i == 2:
                colspecs=[(0, 14), (14, 21), (21, 29), (29, None)]
            else:
                colspecs=[(0, 25), (25, None)]

            df_descr_i = pd.read_fwf(io.StringIO(tables_descr[i] + '\n' + tables_descr[i+1]),colspecs=colspecs)

            if "Interface" in df_descr_i.columns:
                df_descr_i.rename(columns={'Interface': 'Port'}, inplace=True)

            df_descr = pd.concat([df_descr, df_descr_i[['Port', 'Description']]], ignore_index=True)

        status_output = '\n'.join(
            line for line in status_output.strip().split('\n') if not line.strip().startswith('-')
        )

        df_stat = pd.read_fwf(io.StringIO(status_output), colspecs=[(0, 14), (14, 32), (32, 42), (42, 52), (52, 60), (60, 68), (68, 79)])

        df_stat.to_excel("stat.xlsx", index=False)


        df = df_stat.merge(df_descr[['Port', 'Description']], on='Port', how='inner')


        not_added = df_descr[~df_descr['Port'].isin(df['Port'])]
        if not_added.shape[0] !=0 :
            logging.info("Элементы, которые не были добавлены из df_desc: %s", ip_address)
            logging.info("%s", not_added)

        not_added = df_stat[~df_stat['Port'].isin(df['Port'])]
        if not_added.shape[0] !=0 :
            logging.info("Элементы, которые не были добавлены из df_stat:")
            logging.info("%s", not_added)


        return df
        

if __name__ == "__main__":
    user = input('Username: ')
    password = getpass.getpass('Password: ')

    if input('Continue(y/n)? ').lower() == 'y':

        df = pd.DataFrame(columns=['Port', 'Status', 'Description'])
        with ThreadPoolExecutor(max_workers=8) as executor:
            future_list = [executor.submit(get_df_interfaces, list_devices[device], user ,password) for device in list_devices.keys()]

            for future in as_completed(future_list):
                try:
                    df_interface_records = future.result()
                    if df_interface_records is not None:
                            df = pd.concat([df, df_interface_records], ignore_index=True)

                except Exception as exp:
                    logging.error("Exception in future result")
                    logging.exception(exp)
        
        
        df.to_excel(f"result_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.xlsx", index=False)

