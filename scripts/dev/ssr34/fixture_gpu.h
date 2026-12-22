#pragma once
#define main legacy_main
#include "../ssr33/cache-material.cpp"
#undef main

static void upload(Gpu& g,Buffer& buf,const fs::path& path,UINT bytes) {
    std::ifstream in(path,std::ios::binary|std::ios::ate);
    if(!in || in.tellg()!=bytes){fprintf(stderr,"bad input %s\n",path.string().c_str());exit(2);}
    std::vector<char> data(bytes);
    in.seekg(0);in.read(data.data(),bytes);
    if(!in)exit(2);
    g.ctx->UpdateSubresource(buf.b.get(),0,nullptr,data.data(),0,0);
}
