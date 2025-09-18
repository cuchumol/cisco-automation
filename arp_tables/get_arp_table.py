import paramiko, traceback

def get_arp_table(ip_address, user, password):
    last_split = ''
    try:
        is_exp = False
        arp_output = None

        print(f"Connect to {ip_address}")
        try:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                ssh.connect(ip_address, username=user, password=password, timeout=15)
                try:
                    stdin, stdout, stderr = ssh.exec_command('show ip arp')
                    arp_output = stdout.read().decode('utf-8')
                except Exception as exp_2:
                    is_exp = True
                    print(f"{ip_address}: throws exception - {exp_2}")
            except Exception as exp:
                is_exp = True
                print(f'\n{ip_address}: Cannot connect - {exp}\n')
            finally:
                ssh.close()
        except Exception as exp_1:
            is_exp = True
            print(f'{ip_address}: Paramiko throws exception - {exp_1}')

        if not is_exp and arp_output is not None:
            arp_output = arp_output.splitlines()


            index = next((i for i, line in enumerate(arp_output) if line.strip().startswith('Address')), None)
            if index is not None and index >= 0:
                arp_output = arp_output[index+1:]
            else:
                arp_output = arp_output[1:]

            arp_records = []
            for arp_line in arp_output:
                if 'Error' in arp_line:
                    continue
                arp_line_split = arp_line.split()
                if len(arp_line_split) >= 4:
                    arp_records.append({
                        'Address' : arp_line_split[0],
                        'Age' : arp_line_split[1],
                        'MAC_Address' : arp_line_split[2],
                        'Interface' : arp_line_split[3]
                    })

            return arp_records
    except Exception:
        traceback.print_exc()
        print(f'\n{last_split}\n')