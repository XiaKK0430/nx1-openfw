#define _GNU_SOURCE
#define _LARGEFILE64_SOURCE
#include <assert.h>
#include <elf.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <unistd.h>

/* Original Thumb fw_validate/CRC and original ARM UI admission function.
 * libc is bound to this static fixture; camera path/framework lookups are
 * redirected to the selected local audit image. No updater entry is invoked. */
#define BASE 0x60000000u
static const char *package_path;
static uint32_t guard=0x1234abcd;
static unsigned blocked_system;
static char current_version[16]="1.41";
typedef int (*validate_fn)(const char *,const char *,int);
typedef int (*version_fn)(const char *,char *,int);
static validate_fn actual_validate;
static version_fn actual_version,actual_user_version;
static uint32_t unsupported(void) {
    fprintf(stderr,"unexpected validator dependency caller=%p\n",__builtin_return_address(0));abort();
}
static unsigned divide_u(unsigned a,unsigned b) { assert(b);return a/b; }
static int print_checked(FILE *f,int flag,const char *fmt,...) {
    (void)flag;va_list ap;va_start(ap,fmt);int rc=vfprintf(f,fmt,ap);va_end(ap);return rc;
}
static size_t read_checked(void *buf,size_t capacity,size_t size,size_t count,FILE *f) {
    assert(!size || count<=capacity/size);return fread(buf,size,count,f);
}
static int system_blocked(const char *command) { (void)command;blocked_system++;return 0; }
static int thread_blocked(void *thread,const void *attr,void *fn,void *arg) {
    (void)attr;(void)fn;(void)arg;*(uint32_t *)thread=0;return 0;
}
static int join_blocked(uint32_t thread,void *value) { (void)thread;(void)value;return 0; }
static int open_readonly(const char *path,int flags) { assert(flags==O_RDONLY);return open(path,flags); }
static uintptr_t resolve(const char *name) {
#define BIND(symbol) if(!strcmp(name,#symbol))return (uintptr_t)symbol
    BIND(memset);BIND(memcpy);BIND(strchr);BIND(strcmp);BIND(strncmp);BIND(strlen);BIND(strcpy);BIND(strcat);
    BIND(fread);BIND(fwrite);BIND(fseek);BIND(ftell);BIND(fclose);BIND(ferror);
    BIND(malloc);BIND(free);BIND(strtol);BIND(rewind);BIND(fgetc);BIND(feof);
    BIND(read);BIND(close);
    if(!strcmp(name,"open64"))return (uintptr_t)open_readonly;
    if(!strcmp(name,"fopen64"))return (uintptr_t)fopen;
    if(!strcmp(name,"stderr"))return (uintptr_t)&stderr;
    if(!strcmp(name,"__stack_chk_guard"))return (uintptr_t)&guard;
    if(!strcmp(name,"__fprintf_chk"))return (uintptr_t)print_checked;
    if(!strcmp(name,"__fread_chk"))return (uintptr_t)read_checked;
    if(!strcmp(name,"__aeabi_uidiv"))return (uintptr_t)divide_u;
    if(!strcmp(name,"system"))return (uintptr_t)system_blocked;
    if(!strcmp(name,"pthread_create"))return (uintptr_t)thread_blocked;
    if(!strcmp(name,"pthread_join"))return (uintptr_t)join_blocked;
    return (uintptr_t)unsupported;
#undef BIND
}
static unsigned char *read_file(const char *path,size_t *size) {
    FILE *f=fopen(path,"rb");assert(f);assert(!fseek(f,0,SEEK_END));
    long length=ftell(f);assert(length>0);rewind(f);
    unsigned char *data=malloc((size_t)length);assert(data);
    assert(fread(data,1,(size_t)length,f)==(size_t)length && !fclose(f));
    *size=(size_t)length;return data;
}
static void load_validator(const char *path) {
    size_t size;unsigned char *image=read_file(path,&size);
    Elf32_Ehdr *e=(Elf32_Ehdr *)image;assert(e->e_machine==EM_ARM);
    assert(mmap((void *)BASE,0x20000,PROT_READ|PROT_WRITE|PROT_EXEC,
                MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0)==(void *)BASE);
    Elf32_Phdr *ph=(Elf32_Phdr *)(image+e->e_phoff);
    for(unsigned i=0;i<e->e_phnum;i++)if(ph[i].p_type==PT_LOAD){
        assert(ph[i].p_vaddr+ph[i].p_memsz<=0x20000 && ph[i].p_offset+ph[i].p_filesz<=size);
        memcpy((void *)(uintptr_t)(BASE+ph[i].p_vaddr),image+ph[i].p_offset,ph[i].p_filesz);
    }
    Elf32_Shdr *sh=(Elf32_Shdr *)(image+e->e_shoff);
    for(unsigned i=0;i<e->e_shnum;i++)if(sh[i].sh_type==SHT_REL){
        Elf32_Rel *rel=(Elf32_Rel *)(image+sh[i].sh_offset);
        Elf32_Shdr *symbols=&sh[sh[i].sh_link];
        Elf32_Sym *sym=(Elf32_Sym *)(image+symbols->sh_offset);
        const char *names=(const char *)image+sh[symbols->sh_link].sh_offset;
        for(unsigned j=0;j<sh[i].sh_size/sizeof(*rel);j++){
            uint32_t *target=(uint32_t *)(uintptr_t)(BASE+rel[j].r_offset);
            unsigned type=ELF32_R_TYPE(rel[j].r_info),index=ELF32_R_SYM(rel[j].r_info);
            uintptr_t value=sym[index].st_shndx?BASE+sym[index].st_value:resolve(names+sym[index].st_name);
            if(type==R_ARM_RELATIVE)*target+=BASE;
            else if(type==R_ARM_ABS32)*target+=(uint32_t)value;
            else { assert(type==R_ARM_GLOB_DAT || type==R_ARM_JUMP_SLOT);*target=(uint32_t)value; }
        }
    }
    free(image);__builtin___clear_cache((char *)BASE,(char *)(BASE+0x20000));
    actual_validate=(validate_fn)(uintptr_t)(BASE+0x3171);
    actual_version=(version_fn)(uintptr_t)(BASE+0x2ec1);
    actual_user_version=(version_fn)(uintptr_t)(BASE+0x2f91);
}
static void jump(uint32_t at,uintptr_t to) {
    uint32_t *p=(uint32_t *)(uintptr_t)at;p[0]=0xe51ff004;p[1]=(uint32_t)to;
}
static unsigned no_log(void) { return 0; }
static const char *lower_project(void) { return "nx1"; }
static const char *project(void) { return "NX1"; }
static unsigned instance(void) { return 1; }
static int has_package(const char *path,int mode) { (void)path;(void)mode;return 0; }
static int ui_validate(const char *path,const char *proj,int mode) {
    (void)path;return actual_validate(package_path,proj,mode);
}
static int ui_version(const char *path,char *out,int n) {
    (void)path;return actual_version(package_path,out,n);
}
static int firmware_info(unsigned key,char *out,int n) {
    assert(key==4 || key==5);
    if(key==5)return actual_user_version(package_path,out,n);
    snprintf(out,(size_t)n,"%s",current_version);return 1;
}
static void load_ui(const char *path) {
    FILE *f=fopen(path,"rb");assert(f);
    const uint32_t starts[]={0x135000,0x3d0000,0x534000,0xda000};
    const uint32_t sizes[]={0x2000,0x20000,0x1000,0x4000};
    for(unsigned i=0;i<4;i++){
        assert(mmap((void *)(uintptr_t)starts[i],sizes[i],PROT_READ|PROT_WRITE|PROT_EXEC,
                    MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0)==(void *)(uintptr_t)starts[i]);
        if(i!=3){
            uint32_t offset=starts[i]-(i==2?0x10000:0x8000);
            assert(!fseek(f,(long)offset,SEEK_SET));assert(fread((void *)(uintptr_t)starts[i],1,sizes[i],f)==sizes[i]);
        }
    }
    assert(!fclose(f));*(FILE **)0x534ed0=stderr;
    jump(0xdc2f8,(uintptr_t)instance);jump(0xdd5a0,(uintptr_t)lower_project);
    jump(0xdbf2c,(uintptr_t)memset);jump(0xdd810,(uintptr_t)snprintf);
    jump(0xdb728,(uintptr_t)has_package);jump(0xdbac4,(uintptr_t)strlen);
    jump(0xdc778,(uintptr_t)no_log);jump(0xdd648,(uintptr_t)project);
    jump(0xddd50,(uintptr_t)ui_validate);jump(0xdc3b8,(uintptr_t)ui_version);
    jump(0xdad20,(uintptr_t)malloc);jump(0xdb260,(uintptr_t)free);
    jump(0xddbdc,(uintptr_t)strtol);jump(0x1355dc,(uintptr_t)firmware_info);
    __builtin___clear_cache((char *)0x135000,(char *)0x137000);
    __builtin___clear_cache((char *)0xda000,(char *)0xde000);
}
int main(int argc,char **argv) {
    assert(argc==4);
    struct rlimit core={0,0};assert(!setrlimit(RLIMIT_CORE,&core));
    package_path=argv[1];load_validator(argv[2]);
    assert(actual_validate(package_path,"NX1",0)==0);
    assert(actual_validate(package_path,"NX1",1)==0 && blocked_system==1);
    assert(actual_validate(package_path,"WRONG_PROJECT",0)!=0);
    char version[1024]={0};assert(actual_version(package_path,version,sizeof(version))==0);
    assert(actual_user_version(package_path,version,sizeof(version))==0 && !strcmp(version,"1.43"));
    load_ui(argv[3]);
    typedef unsigned (*ui_fn)(unsigned);
    ui_fn ui=(ui_fn)(uintptr_t)0x135aa0;
        strcpy(current_version,"1.41");assert(ui(0)==1);assert(ui(1)==1);
        strcpy(current_version,"1.42");assert(ui(0)==1);assert(ui(1)==1);
        strcpy(current_version,"1.43");assert(ui(0)==1);assert(ui(1)==1);
        strcpy(current_version,"1.44");assert(ui(0)==0);assert(ui(1)==1);
    strcpy(current_version,"2.41");assert(ui(0)==0);
    puts("{\"fw_version\":\"1.43\",\"native_fw_validate_passed\":true,\"native_crc_all_entries\":true,"
            "\"ui_common_menu_branch_passed\":true,"
         "\"ui_body_rule_passed\":true,\"upgrade_from_141_passed\":true,\"upgrade_from_142_passed\":true,"
         "\"same_version_143_passed\":true,\"higher_version_144_rejected\":true,"
         "\"actual_ui_function_executed\":true,\"wrong_project_rejected\":true,\"downgrade_rejected\":true,"
         "\"camera_path_framework\":\"synthetic redirect to selected local audit image\","
         "\"real_dynamic_loader_executed\":false,"
         "\"system_commands_blocked\":true,\"flash_entry_invoked\":false}");
    return 0;
}