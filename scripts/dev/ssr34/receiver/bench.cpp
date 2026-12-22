// Replays an exported native reflection chain with its original state, and candidate variants of it.
// bench <mode,mode,...> <reps> <out dir> <verify 0|1> <chain folder>...
#define main legacy_main
#include "../../ssr33/cache-material.cpp"
#undef main
#include "replay.h"

int main(int argc,char** argv){
    if(argc<6 || getenv("SSR_WARP"))return 2;
    std::vector<std::string> modes;
    {std::stringstream s(argv[1]);for(std::string m;std::getline(s,m,',');)modes.push_back(m);}
    int reps=atoi(argv[2]);fs::path dest=argv[3];bool verify=atoi(argv[4]);
    fs::path here=fs::path(__FILE__).parent_path();
    Gpu g;g.Init();
    Ptr<IDXGIDevice> dx;Check(g.dev->QueryInterface(__uuidof(IDXGIDevice),(void**)dx.put()),"dxgi");
    Ptr<IDXGIAdapter> adapter;Check(dx->GetAdapter(adapter.put()),"adapter");
    DXGI_ADAPTER_DESC desc;adapter->GetDesc(&desc);
    if(!wcsstr(desc.Description,L"9070 XT"))return 3;
    Shaders shaders(g,here);
    auto dis=query(g,D3D11_QUERY_TIMESTAMP_DISJOINT);
    std::vector<Ptr<ID3D11Query>> stamps;
    for(int i=0;i<64;i++)stamps.push_back(query(g,D3D11_QUERY_TIMESTAMP));
    LARGE_INTEGER hz;QueryPerformanceFrequency(&hz);
    for(int a=5;a<argc;a++){
        fs::path dir=argv[a];std::string name=dir.filename().string();
        Chain chain(g,dir);
        std::vector<std::unique_ptr<Replay>> runs;
        for(auto& m:modes)runs.push_back(std::make_unique<Replay>(g,chain,shaders,m));
        for(int rep=verify?0:a==5?-60:-2;rep<reps;rep++)for(size_t o=0;o<modes.size();o++){
            size_t v=(o+rep+60+a)%modes.size();
            auto& run=*runs[v];
            std::vector<std::string> keys;int n=0;run.restore();
            LARGE_INTEGER c0,c1;QueryPerformanceCounter(&c0);
            g.ctx->Begin(dis.get());g.ctx->End(stamps[n++].get());
            run.play([&](const std::string& key){keys.push_back(key);g.ctx->End(stamps[n++].get());},nullptr);
            g.ctx->End(dis.get());QueryPerformanceCounter(&c1);
            auto clock=get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(g,dis.get());
            std::vector<UINT64> t(n);for(int k=0;k<n;k++)t[k]=get<UINT64>(g,stamps[k].get());
            if(rep<0)continue;
            if(clock.Disjoint || !clock.Frequency){fprintf(stderr,"disjoint %s\n",name.c_str());rep--;break;}
            printf("%s %s %d %.6f %.6f",name.c_str(),modes[v].c_str(),rep,(t[n-1]-t[0])*1000./clock.Frequency,(c1.QuadPart-c0.QuadPart)*1000./hz.QuadPart);
            for(int k=1;k<n;k++)printf(" %s=%.6f",keys[k-1].c_str(),(t[k]-t[k-1])*1000./clock.Frequency);
            puts("");
        }
        fflush(stdout);
        if(verify)for(size_t v=0;v<modes.size();v++){
            auto out=dest/name/modes[v].substr(0,modes[v].find(':'));fs::create_directories(out);
            // Every native draw is compared where it happens. Candidates are compared on the final maps.
            runs[v]->restore();runs[v]->play([](const std::string&){},[&](const Step& s){
                auto got=runs[v]->read(s.dest,s.mip);auto want=ReadAll(dir/s.output);
                size_t bad=got.size()==want.size()?0:want.size();
                for(size_t i=0;i+4<=got.size()&&!bad&&i+4<=want.size();i+=4)if(memcmp(&got[i],&want[i],4))bad++;
                size_t words=0;if(got.size()==want.size())for(size_t i=0;i+4<=got.size();i+=4)words+=memcmp(&got[i],&want[i],4)!=0;
                printf("check %s %s %d %s mip %u words %zu of %zu\n",name.c_str(),modes[v].c_str(),s.event,s.key.c_str(),s.mip,words,want.size()/4);
            });
            for(auto& r:chain.roles)if(r.first=="ssr"||r.first=="water"||r.first=="depth"||r.first.rfind("scene",0)==0)
                for(UINT m=0;m<(r.first=="ssr"||r.first=="water"?4u:1u);m++){
                    auto b=runs[v]->read(r.second,m);
                    std::ofstream(out/(r.first+std::to_string(m)+".bin"),std::ios::binary).write(b.data(),b.size());
                }
        }
        fflush(stdout);
    }
}
