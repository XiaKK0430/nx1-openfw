"""Run capture allocation decisions from the actual RTOS with isolated virtual callbacks."""
import hashlib
import struct
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R4,
                               UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_SP,
                               UC_ARM_REG_LR, UC_ARM_REG_PC, UC_CPU_ARM_CORTEX_A7)

BASE = 0x80000000
MANAGER = 0x200000
TABLE = 0x500000
STOP = TABLE + 0x8000
BUFFER = 0x40000000
MIB = 1 << 20
RTOS = 'e3386ac36edac0fa67fa904cf6f295527e240f66a4b9f19cd78fcdcd47cb92d7'


def check(image):
    if not __debug__ or hashlib.sha256(image).hexdigest()!=RTOS:
        raise ValueError('unverified RTOS')
    cpu = Uc(UC_ARCH_ARM,UC_MODE_ARM)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A7)
    cpu.mem_map(BASE,0xc00000)
    cpu.mem_write(BASE,image)
    cpu.mem_map(MANAGER,0x200000)
    cpu.mem_map(TABLE,0x10000)

    def store(address, value):
        cpu.mem_write(address,struct.pack('<I',value))

    store(MANAGER,TABLE)
    store(MANAGER+0x1a8108,BUFFER)
    store(MANAGER+0x1a87ec,TABLE+0x400)
    store(TABLE+0x400,BUFFER+0x4000)
    for offset in (0x64,0x8c,0x94,0xa0):
        store(TABLE+offset,TABLE+0x1000+offset)
    observed = []

    def callback(machine, address, size, context):
        if address in (0x8004175c,0x800418b8):
            pass
        elif address == 0x8008a280:
            machine.reg_write(UC_ARM_REG_R0,short_mode)
        elif address == TABLE+0x1094:
            machine.reg_write(UC_ARM_REG_R0,1)
        elif address == TABLE+0x1064:
            observed.append(('trim',machine.reg_read(UC_ARM_REG_R2)))
        elif address == TABLE+0x10a0:
            observed.append(('pop',machine.reg_read(UC_ARM_REG_R1)))
        elif address == TABLE+0x108c:
            observed.append(('push',machine.reg_read(UC_ARM_REG_R1)))
            machine.reg_write(UC_ARM_REG_R0,success)
        else:
            return
        machine.reg_write(UC_ARM_REG_PC,machine.reg_read(UC_ARM_REG_LR))

    cpu.hook_add(UC_HOOK_CODE,callback)

    def execute(start, end=STOP):
        cpu.reg_write(UC_ARM_REG_SP,TABLE+0xf000)
        cpu.reg_write(UC_ARM_REG_LR,STOP)
        cpu.emu_start(start,end,count=256)
        assert cpu.reg_read(UC_ARM_REG_PC)==end

    tested = 0
    for short_mode, capacity in ((1,42),(0,60)):
        allocated = capacity*MIB
        store(MANAGER+0x10c,allocated >> 14)
        store(MANAGER+0x11c,allocated >> 14)
        for remainder in (0,1,65535,65536,65537,131071,131072,allocated-26314736):
            for success in (0,1):
                observed.clear()
                store(MANAGER+4,0x20)
                cpu.reg_write(UC_ARM_REG_R0,MANAGER)
                cpu.reg_write(UC_ARM_REG_R1,BUFFER)
                cpu.reg_write(UC_ARM_REG_R2,allocated-remainder)
                execute(0x80089054)
                keep = ((allocated-remainder+65535)//65536)*65536
                trim = [('trim',keep)] if remainder>65536 else []
                assert observed==trim+[('pop',BUFFER+0x4000),('push',short_mode)],observed
                assert cpu.mem_read(MANAGER+4,1)[0]==(0x20 if success else 0x60)
                tested += 1
        store(MANAGER+0x6c,1500)
        store(MANAGER+0x104,42*MIB)
        for flags in range(8):
            for index in range(3):
                store(MANAGER+0x1a8838+4*index, flags & (1<<index))
            for shot in (0,1):
                cpu.reg_write(UC_ARM_REG_R0,MANAGER)
                cpu.reg_write(UC_ARM_REG_R1,shot)
                execute(0x8008ad50)
                assert cpu.reg_read(UC_ARM_REG_R0)==(1500-42*flags.bit_count())//capacity
                tested += 1
    cpu.reg_write(UC_ARM_REG_R6,MANAGER)
    for mode in range(10):
        cpu.reg_write(UC_ARM_REG_R0,0x40000+mode)
        execute(0x8017c1f0,0x8017c210)
        assert cpu.reg_read(UC_ARM_REG_R8)==int(3<=mode<=7)
        tested += 1
    for enabled in (0,1):
        for value in (167,168,169):
            store(MANAGER+12,enabled)
            store(MANAGER+28,value)
            cpu.reg_write(UC_ARM_REG_R4,MANAGER)
            execute(0x8017c2e0,0x8017c2f8)
            assert cpu.reg_read(UC_ARM_REG_R7)==1+int(enabled and value>168)
            tested += 1
    return tested


if __name__=='__main__':
    source = Path(__file__).resolve().parents[1]/'r121/candidate/nx1-unified-143-r121-e3386ac3.bin'
    with source.open('rb') as stream:
        stream.seek(16398449)
        print('PASS capture decisions:',check(stream.read(11751744)))