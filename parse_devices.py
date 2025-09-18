from ciscoconfparse import CiscoConfParse

import yaml, IPy, ipaddress, openpyxl, re, copy
import paramiko, traceback, getpass
from datetime import datetime
import threading
from concurrent.futures import ThreadPoolExecutor, wait, ALL_COMPLETED
import queue
from config.config import list_devices
import logging



logging.basicConfig(
    level=logging.INFO,  
    format="%(asctime)s [%(levelname)s] %(message)s",
)



MAX_THREADS = 7


def contains_only_numbers_dots_and_slash(s):
    return bool(re.match(r'^[0-9/.]+$', s))


def get_prefix_length(mask):
    try:
        ip_network = ipaddress.IPv4Network(f"0.0.0.0/{mask}", strict=False)
        return ip_network.prefixlen
    except ValueError:
        pass
    try:
        ip_network = ipaddress.IPv6Network(f"::/{mask}", strict=False)
        return ip_network.prefixlen
    except ValueError:
        pass

    return None


def is_network_address(addr):
    try:
        ip_network = ipaddress.IPv4Network(addr)
        return True
    except ipaddress.AddressValueError:
        pass

    try:
        ip_network = ipaddress.IPv6Network(addr)
        return True
    except ipaddress.AddressValueError:
        pass

    return False


def find_index_ip_address(line_split):
    if 'deny' in line_split:
        return -2
    for i, line in enumerate(line_split):
        try:
            ip_obj = IPy.IP(line)
            if '.' in line or ':' in line:
                return i
        except Exception:
            continue

    return -1


def load_template_yml(file_template):
    with open(file_template, 'r') as template_file:
        template = yaml.safe_load(template_file)
    return template



# load templates
interface_template = load_template_yml("templates/interface.yml")
prefix_template = load_template_yml("templates/prefix.yml")
vlan_template = load_template_yml("templates/vlan.yml")
line_vty_template = load_template_yml("templates/line_vty.yml")


# queues

task_queue = queue.Queue()


def parse_device(device, ip_address, user, password):
    try:
        logging.info("Connect to device %s %s", device, ip_address)

        is_exp = False
        output = None

        try:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                ssh.connect(ip_address, username=user, password=password)
                try:
                    stdin, stdout, stderr = ssh.exec_command('show running-config')
                    output = stdout.read().decode('utf-8')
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


        if is_exp or output is None:
            logging.info("Nothing parse %s", device)

        logging.info("Parse configuration %s", device)
        parse = CiscoConfParse(output.splitlines())
        # hostname
        hostname_line = parse.find_objects(r'^hostname')
        if hostname_line:
            host_name = hostname_line[0].text.split()[1]
        else:
            host_name = None

        # interfaces
        interfaces = parse.find_objects(r'^interface')

        global_list_prefixes = []

        list_channels = {}
        list_access_lists = {}

        for interface in interfaces:
            if interface.text.split()[1] == 'breakout':
                continue

            interface_info = dict(copy.deepcopy(interface_template))

            interface_info['interface']['device'] = device
            interface_info['interface']['hostname'] = host_name
            interface_info['interface']['name'] = interface.text.split()[1]
            interface_info['interface']['state'] = 'no shutdown'
            vrf_member = None

            list_addresses = []
            list_prefixes = []
            list_vlan_vid = []

            # add aggregate interface in list_channels
            if 'port-channel' in interface_info['interface']['name'].lower():
                list_channels[interface_info['interface']['name'].lower().split('.')[0].replace('port-channel', '')] = \
                    interface_info['interface']['name']

            for child in interface.children:
                #print(' ', child.text)

                if 'remove' in child.text:
                    print(interface.text, child.text)

                line_i_split = child.text.split()

                # add to lag
                if 'channel-group' == line_i_split[0]:
                    if line_i_split[1] in list_channels.keys():
                        interface_info['interface']['lag'] = list_channels[line_i_split[1]]

                elif 'shutdown' == line_i_split[0]:
                    interface_info['interface']['state'] = line_i_split[0]


                elif 'vrf' == line_i_split[0]:
                    interface_info['interface']['vrf'] = line_i_split[2]


                elif 'encapsulation' == line_i_split[0] and 'dot1q' == line_i_split[1]:
                    interface_info['interface']['dot1q'] = line_i_split[2]
                    interface_info['interface']['vlan_vid'] = line_i_split[2]
                    list_vlan_vid.append(line_i_split[2])

                # ip address of interface
                elif 'ip' == line_i_split[0] and 'address' == line_i_split[1]:

                    # ip address 10.0.0.1/24
                    if len(line_i_split) == 3:
                        ip = IPy.IP(line_i_split[2].split('/')[0])
                        str_ip = str(ip) + '/' + line_i_split[2].split('/')[1]


                    # ip address 10.0.0.1 255.255.255.0
                    else:
                        ip = IPy.IP(line_i_split[2])
                        mask = str(IPy.IP(f"{line_i_split[2]}/{line_i_split[3]}", make_net=True)).split('/')[1]
                        str_ip = str(ip) + '/' + str(mask)

                        # add prefix in list_prefixes
                    if ip.version() == 4:
                        list_prefixes.append(str(ipaddress.IPv4Network(str_ip, strict=False)))
                    else:
                        list_prefixes.append(str(ipaddress.IPv6Network(str_ip, strict=False)))

                    list_addresses.append(str_ip)

                # family ethernet switching
                elif 'switchport' == line_i_split[0]:

                    # mode
                    if len(line_i_split) == 3:
                        if line_i_split[1] == 'mode':
                            interface_info['interface']['mode'] = ' '.join([line_i_split[k] for k in range(2, len(line_i_split))])

                    # vlans
                    elif len(line_i_split) > 2:
                        if line_i_split[2] == 'allowed':
                            if 'add' == line_i_split[4]:
                                list_vlan_vid.append(line_i_split[5])
                            else:
                                list_vlan_vid.clear()
                                list_vlan_vid.append(line_i_split[4])
                        elif line_i_split[2] == 'native':
                            interface_info['interface']['native'] = line_i_split[4]
                        elif line_i_split[2] == 'encapsulation' and line_i_split[3] == 'dot1q':
                            interface_info['interface']['dot1q'] = 'all'
                            interface_info['interface']['vlan_vid'] = 'all'


                elif 'description' == line_i_split[0]:
                    interface_info['interface']['description'] = line_i_split[1]

            if len(list_addresses) > 0:
                interface_info['interface']['ip'] = list_addresses

            if 'vlan' in interface_info['interface']['name'].lower():
                interface_info['interface']['vlan_vid'] = interface_info['interface']['name'].lower().replace('vlan', '')
                list_vlan_vid.append(interface_info['interface']['vlan_vid'])

            # only unique vlan vid
            if len(list_vlan_vid) > 0:
                list_vlan_vid = list(set(list_vlan_vid))
                interface_info['interface']['vlan_vid'] = ','.join(list_vlan_vid)
                if interface_info['interface']['dot1q'] is not None:
                    interface_info['interface']['dot1q'] = ','.join(list_vlan_vid)
            # add prefix into excel
            if len(list_prefixes) > 0:
                vlan_list = []

                for prefix in list_prefixes:

                    prefix_info = dict(copy.deepcopy(prefix_template))
                    prefix_info['prefix']['device'] = device
                    prefix_info['prefix']['hostname'] = host_name
                    prefix_info['prefix']['prefix'] = prefix
                    prefix_info['prefix']['interface'] = interface_info['interface']['name']
                    prefix_info['prefix']['vrf'] = interface_info['interface']['vrf']
                    prefix_info['prefix']['state'] = interface_info['interface']['state']
                    prefix_info['prefix']['dot1q'] = interface_info['interface']['dot1q']



                    # add prefix vlan
                    if 'vlan' in interface_info['interface']['name'].lower():
                        prefix_info['prefix']['vlan'] = interface_info['interface']['name'].lower().replace('vlan', '')

                    elif interface_info['interface']['dot1q'] is not None:
                        prefix_info['prefix']['vlan'] = interface_info['interface']['dot1q']

                    elif '.' in interface_info['interface']['name']:
                        prefix_info['prefix']['vlan'] = interface_info['interface']['name'].split('.')[1]

                    else:
                        prefix_info['prefix']['vlan'] = None


                    if prefix_info['prefix']['vlan'] is not None:
                        vlan_list.append(prefix_info['prefix']['vlan'])

                    task_queue.put(['prefix', [value for value in prefix_info['prefix'].values()]])
                    prefix_info['prefix']['vlan'] = [prefix_info['prefix']['vlan']]
                    global_list_prefixes.append(prefix_info['prefix'])

            # add interface into excel
            sheet = []
            for value in interface_info['interface'].values():
                if value is None:
                    sheet.append('')
                elif isinstance(value, list):
                    sheet.append(', '.join(value))
                else:
                    sheet.append(value)

            task_queue.put(['interface', sheet])
        # access-list
        ip_access_lists = parse.find_objects(r'^ip access-list')
        for access_list in ip_access_lists:
            line_split = access_list.text.split()
            list_access_lists[line_split[2]] = []

            for child in access_list.children:
                line_i_split = child.text.split()
                index_ip = find_index_ip_address(line_i_split)
                if index_ip >= 0:

                    address = line_i_split[index_ip]


                    if '/' not in address and len(line_i_split) > index_ip + 1 and contains_only_numbers_dots_and_slash(
                            line_i_split[index_ip + 1]):
                        mask = get_prefix_length(line_i_split[index_ip + 1])

                        if mask is not None:
                            str_ip = f"{address}/{mask}"

                            if IPy.IP(address).version() == 4:
                                list_access_lists[line_split[2]].append(str(ipaddress.IPv4Network(str_ip, strict=False)))
                            else:
                                list_access_lists[line_split[2]].append(str(ipaddress.IPv6Network(str_ip, strict=False)))
                        else:
                            list_access_lists[line_split[2]].append(address)

                    else:

                        list_access_lists[line_split[2]].append(address)


        # add vlans and list vty sheets

        list_vlan_vid = []
        vlan_list = parse.find_objects(r'^vlan')
        for vlan in vlan_list:
            line_split = vlan.text.split()

            vlan_info = dict(copy.deepcopy(vlan_template))

            vlan_info['vlan']['device'] = device
            vlan_info['vlan']['hostname'] = host_name

            if '-' in line_split[1] or ',' in line_split[1]:
                vlan_split = line_split[1].split(',')

                for vlan_vid in vlan_split:
                    if '-' in vlan_vid:
                        range_vlan_split = vlan_vid.split('-')
                        for j in range(int(range_vlan_split[0]), int(range_vlan_split[1]) + 1):
                            list_vlan_vid.append(str(j))

                    else:
                        list_vlan_vid.append(vlan_vid)

            else:
                if not line_split[1].isdigit():
                    continue
                vlan_info['vlan']['vlan_vid'] = line_split[1]

                if vlan_info['vlan']['vlan_vid'] in list_vlan_vid:
                    list_vlan_vid = [vlan_vid for vlan_vid in list_vlan_vid if vlan_vid != vlan_info['vlan']['vlan_vid']]

                vlan_info['vlan']['prefixes'] = None
                vlan_prefixes = []

                for prefix in global_list_prefixes:

                    if prefix['vlan'] is not None and len(prefix['vlan']) > 0:

                        if vlan_info['vlan']['vlan_vid'] in prefix['vlan']:
                            prefix['vlan'].remove(vlan_info['vlan']['vlan_vid'])
                            vlan_prefixes.append(prefix['prefix'])

                if len(vlan_prefixes) > 0:
                    vlan_info['vlan']['prefixes'] = ', '.join(list(set(vlan_prefixes)))

                for child in vlan.children:
                    line_split = child.text.split()

                    if 'name' == line_split[0]:
                        vlan_info['vlan']['name'] = line_split[1]

                task_queue.put(['vlan', [value for value in vlan_info['vlan'].values()]])
        # line vty
        line_vty_list = parse.find_objects(r'^line vty')
        for line_vty in line_vty_list:

            line_vty_info = dict(copy.deepcopy(line_vty_template))

            line_vty_info['line_vty']['device'] = device
            line_vty_info['line_vty']['hostname'] = host_name

            line_vty_info['line_vty']['line_vty'] = line_vty.text
            for child in line_vty.children:
                if 'access-class' in child.text:
                    line_split = child.text.split()
                    line_vty_info['line_vty']['access_list'] = line_split[1]
                    if line_split[1] in list_access_lists.keys():
                        for addr in list_access_lists[line_split[1]]:

                            if is_network_address(addr):
                                line_vty_info['line_vty']['prefixes'].append(addr)
                            else:
                                line_vty_info['line_vty']['addresses'].append(addr)

            if len(line_vty_info['line_vty']['prefixes']) > 0:
                for prefix in line_vty_info['line_vty']['prefixes']:
                    prefix_info = dict(copy.deepcopy(prefix_template))

                    prefix_info['prefix']['device'] = device
                    prefix_info['prefix']['hostname'] = host_name
                    prefix_info['prefix']['prefix'] = prefix
                    prefix_info['prefix']['interface'] = line_vty_info['line_vty']['line_vty']

                    task_queue.put(['prefix', [value for value in prefix_info['prefix'].values()]])

            line_vty_info['line_vty']['addresses'] = '\n'.join(line_vty_info['line_vty']['addresses'])
            line_vty_info['line_vty']['prefixes'] = '\n'.join(line_vty_info['line_vty']['prefixes'])
            task_queue.put(['line_vty', [value for value in line_vty_info['line_vty'].values()]])

        other_vlans = {}
        for prefix in global_list_prefixes:
            if prefix['vlan'] is not None and len(prefix['vlan']) > 0:
                for vlan_vid in prefix['vlan']:

                    if vlan_vid in other_vlans.keys():
                        other_vlans[vlan_vid]['prefixes'] += f"\n{prefix['prefix']}"
                    else:
                        vlan_info = dict(copy.deepcopy(vlan_template))
                        if vlan_vid in list_vlan_vid:
                            list_vlan_vid = [_vlan_vid for _vlan_vid in list_vlan_vid if vlan_vid != _vlan_vid]

                        vlan_info['vlan']['device'] = prefix['device']
                        vlan_info['vlan']['hostname'] = prefix['hostname']
                        vlan_info['vlan']['vlan_vid'] = vlan_vid
                        vlan_info['vlan']['prefixes'] = prefix['prefix']

                        other_vlans[vlan_vid] = vlan_info['vlan']

        for vlan_vid in other_vlans.keys():
            task_queue.put(['vlan', [value for value in other_vlans[vlan_vid].values()]])
        for vlan_vid in list_vlan_vid:
            vlan_info = dict(copy.deepcopy(vlan_template))
            vlan_info['vlan']['device'] = device
            vlan_info['vlan']['hostname'] = host_name
            vlan_info['vlan']['vlan_vid'] = vlan_vid
            task_queue.put(['vlan',[value for value in vlan_info['vlan'].values()]])
        logging.info("Finish parse %s", device)
    except Exception:
        logging.error("%s: parse_device throws exception during templates device", ip_address)
        traceback.print_exc()


def fill_tables():
    try:
        # excel tables
        parse_table = openpyxl.Workbook()
        sheet_interfaces = parse_table.create_sheet(title='Interfaces')
        sheet_vlans = parse_table.create_sheet(title='Vlans')
        sheet_prefixes = parse_table.create_sheet(title='Prefixes')
        #sheet_hsrp = parse_table.create_sheet(title='HSRP')
        sheet_line_vty = parse_table.create_sheet(title='Line vty')

        sheet_interfaces['A1'] = 'device'
        sheet_interfaces['B1'] = 'hostname'
        sheet_interfaces['C1'] = 'interface'
        sheet_interfaces['D1'] = 'description'
        sheet_interfaces['E1'] = 'ip'
        sheet_interfaces['F1'] = 'state'
        sheet_interfaces['G1'] = 'lag'
        sheet_interfaces['H1'] = 'mode'
        sheet_interfaces['I1'] = 'native'
        sheet_interfaces['J1'] = 'dot1q'
        sheet_interfaces['K1'] = 'vid'
        sheet_interfaces['L1'] = 'vrf'

        sheet_vlans['A1'] = 'device'
        sheet_vlans['B1'] = 'hostname'
        sheet_vlans['C1'] = 'name'
        sheet_vlans['D1'] = 'vid'
        sheet_vlans['E1'] = 'prefix'




        sheet_prefixes['A1'] = 'device'
        sheet_prefixes['B1'] = 'hostname'
        sheet_prefixes['C1'] = 'prefix'
        sheet_prefixes['D1'] = 'vid'
        sheet_prefixes['E1'] = 'interface name'
        sheet_prefixes['F1'] = 'vrf'
        sheet_prefixes['G1'] = 'state'
        sheet_prefixes['H1'] = 'dot1q'

        sheet_line_vty['A1'] = 'device'
        sheet_line_vty['B1'] = 'hostname'
        sheet_line_vty['C1'] = 'line vty'
        sheet_line_vty['D1'] = 'access_list'
        sheet_line_vty['E1'] = 'addresses'
        sheet_line_vty['F1'] = 'prefixes'



        while True:
            task_item = task_queue.get()
            if task_item is None:
                break

            if task_item[0] == 'vlan':
                sheet_vlans.append(task_item[1])
            elif task_item[0] == 'prefix':
                sheet_prefixes.append(task_item[1])
            elif task_item[0] == 'line_vty':
                sheet_line_vty.append(task_item[1])
            elif task_item[0] == 'interface':
                sheet_interfaces.append(task_item[1])


        # prepare excel
        columns_with_wrap = ['E1', 'F1']
        for col_letter in columns_with_wrap:
            for row in sheet_line_vty.iter_rows(min_row=2, max_row=sheet_line_vty.max_row,
                                                min_col=sheet_line_vty[col_letter].column,
                                                max_col=sheet_line_vty[col_letter].column):
                for cell in row:
                    cell.alignment = openpyxl.styles.Alignment(wrapText=True)

        # Save table
        filename = f"tables/data_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.xlsx"

        parse_table.save(filename)
        parse_table.save('tables/data.xlsx')

        parse_table.close()

        logging.info("Save to %s", filename)
    except Exception as exp:
        traceback.print_exc()


def parse_devices():
    start_time = datetime.now()

    user = input('Input username: ')
    password = getpass.getpass('Input password: ')

    with ThreadPoolExecutor(max_workers=MAX_THREADS) as executor:
        thread_fill_table = threading.Thread(target=fill_tables)
        thread_fill_table.start()
        future_list = [executor.submit(parse_device, device, ip_address, user, password) for device, ip_address in list_devices.items()]

        wait(future_list, return_when=ALL_COMPLETED)

        task_queue.put(None)
        thread_fill_table.join()

    logging.info("Required time: %s", datetime.now() - start_time)

if __name__ == '__main__':
    parse_devices()