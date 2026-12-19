// Small C wrapper around the LZHAM 1.x decoder for tools/restore_original_assets.py.
// LZHAM: https://github.com/richgel999/lzham_codec. Newer compilers also need
// `#include <cstdint>` at the top of lzhamdecomp/lzham_core.h. Build:
//   g++ -O2 -fPIC -shared -w -fpermissive -fno-strict-aliasing -D__forceinline=inline \
//     -Ilzham_codec/include -Ilzham_codec/lzhamdecomp \
//     tools/lzham_shim.cpp lzham_codec/lzhamdecomp/*.cpp -o libunlz.so
#include "lzham_core.h"
#include "lzham_decomp.h"
#include <string.h>
extern "C" int unlz(const unsigned char*s,size_t n,unsigned char*d,size_t*dn,unsigned dict,unsigned*ad){
 lzham_decompress_params p; memset(&p,0,sizeof p); p.m_struct_size=sizeof p; p.m_dict_size_log2=dict;
 p.m_decompress_flags=LZHAM_DECOMP_FLAG_OUTPUT_UNBUFFERED|LZHAM_DECOMP_FLAG_COMPUTE_ADLER32;
 return lzham::lzham_lib_decompress_memory(&p,d,dn,s,n,ad);}
