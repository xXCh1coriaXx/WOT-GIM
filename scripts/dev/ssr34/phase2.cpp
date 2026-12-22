#include "fixture_gpu.h"

int main(int argc,char** argv) {
    if((argc!=4 && argc!=5 && argc!=6 && argc!=7) || getenv("SSR_WARP"))return 2;
    const bool screening=argc==7;
    const bool candidate=screening && !strcmp(argv[6],"candidate");
    if(screening && !candidate && strcmp(argv[6],"seed"))return 2;
    const bool split=screening?candidate:argc>=5, motion=argc==6 || candidate;
    LARGE_INTEGER frequency{},start{},finish{};
    if(screening)QueryPerformanceFrequency(&frequency);
    fs::path src=argv[1],root=argv[2];
    Gpu g;g.Init();auto ctx=g.ctx.get();
    Ptr<IDXGIDevice> dx;Check(g.dev->QueryInterface(__uuidof(IDXGIDevice),(void**)dx.put()),"dxgi");
    Ptr<IDXGIAdapter> adapter;Check(dx->GetAdapter(adapter.put()),"adapter");
    DXGI_ADAPTER_DESC desc;adapter->GetDesc(&desc);
    std::fwprintf(stderr,L"Adapter %ls\n",desc.Description);
    if(!wcsstr(desc.Description,L"9070 XT"))return 3;
    auto shader=[&](const char* entry,int threads=256,bool selected=false,bool count=false,int policy=0){
        std::string source="#define PROJECT_THREADS "+std::to_string(threads)+"\n";
        if(motion)source+="#define SSR34_MOTION 1\n#define MOTION_POLICY "+std::to_string(policy)+"\n";
        if(split)source+="#define SSR34_SPLIT 1\n";
        if(selected)source+="#define SSR34_SELECT 1\n";
        if(count)source+="#define SSR34_COUNT 1\n";
        auto path=src/"observations.hlsl";
        auto body=ReadAll(path);source.append(body.data(),body.size());
        auto code=g.Compile(source.data(),source.size(),entry,"cs_5_0",path.string().c_str());
        if(screening){
            fs::path folder=fs::path(argv[4])/"dxbc";
            fs::create_directories(folder);
            auto file=folder/(std::string(entry)+"-"+std::to_string(threads)+".bin");
            std::ofstream dump(file,std::ios::binary);
            dump.write(code.data(),code.size());
            if(!dump)exit(9);
        }
        Ptr<ID3D11ComputeShader> result;
        Check(g.dev->CreateComputeShader(code.data(),code.size(),nullptr,result.put()),entry);
        return result;
    };
    auto prep=shader("prepare"),select=shader("classify",256,true);
    Ptr<ID3D11ComputeShader> retain;
    if(!split)retain=shader("retain");
    auto validate=shader("validate"),resolve=shader("resolveHistory"),compose=shader("compose");
    Ptr<ID3D11ComputeShader> policies[6];
    Buffer velocity;
    if(motion && !screening){
        velocity.create(g,4*N,4,false);
        for(int i=1;i<6;i++)policies[i]=shader("resolveHistory",256,false,false,i);
    }
    // Unfiltered 256, tiled 256/128/64, then untimed write counters with and without tiles.
    constexpr UINT widths[]={256,256,128,64,256,256};
    static_assert(4*N%256==0 && 4*N/64<=65535 && 4*N==2560*1440);
    Ptr<ID3D11ComputeShader> project[6];
    if(screening)project[candidate?3:0]=shader("projectHistory",candidate?64:256,candidate);
    else for(int v=0;v<(motion?4:split?6:2);v++)
        project[v]=shader("projectHistory",widths[v],v!=0 && v!=4,v>=4);
    Buffer obs[2],raw[3],inputs[5],out[8],hdr[2],counts;
    if(split){
        for(auto& b:hdr)b.create(g,4*N,4,false);
        counts.create(g,2*N,4,true);
    }
    for(auto& b:obs){
        b.create(g,4*N,split?8:16,true);
        D3D11_BUFFER_DESC d;b.b->GetDesc(&d);d.BindFlags|=D3D11_BIND_SHADER_RESOURCE;
        Check(g.dev->CreateBuffer(&d,nullptr,b.b.put()),"history");
        Check(g.dev->CreateUnorderedAccessView(b.b.get(),nullptr,b.uav.put()),"observation UAV");
        Check(g.dev->CreateShaderResourceView(b.b.get(),nullptr,b.srv.put()),"observation SRV");
    }
    for(auto& b:raw)b.create(g,4*N,4,false);
    for(auto& b:inputs)b.create(g,N,16,false);
    ID3D11UnorderedAccessView* u[8]={},*empty[8]={};
    for(int k:{1,2,3,5,6,7}){
        out[k].create(g,k==7?N/256:k==2?4*N:N,k==5||k==6?16:4,true);
        u[k]=out[k].uav.get();
    }
    Ptr<ID3D11Buffer> cb;
    D3D11_BUFFER_DESC cd={416,D3D11_USAGE_DEFAULT,D3D11_BIND_CONSTANT_BUFFER};
    Check(g.dev->CreateBuffer(&cd,nullptr,cb.put()),"params");
    ctx->CSSetConstantBuffers(0,1,&cb.p);
    UINT clear[]={~0u,~0u,~0u,~0u};
    std::ifstream list(argv[3]);std::string name;int frame=0;
    while(std::getline(list,name)){
        fs::path dir=root/name;
        if(motion && (name=="reset/7632" || name=="zoom/7632"))dir=root/"captured/7632";
        if(motion && (name=="recover/7633" || name=="return/7633"))dir=root/"captured/7633";
        auto params=ReadAll(dir/"params.bin");if(params.size()!=416)return 4;
        bool warm=params[332]!=0;
        if(motion && name=="reset/7632"){
            // Deliberately submit unrelated camera history.
            float jump=10;
            float eye;memcpy(&eye,params.data()+16*4,4);
            jump+=eye;memcpy(params.data()+160+16*4,&jump,4);
        }
        if(motion && name=="zoom/7632"){
            float scale;memcpy(&scale,params.data()+22*4,4);
            scale*=2;memcpy(params.data()+160+22*4,&scale,4);
        }
        if(!frame && warm)return 5;
        ctx->UpdateSubresource(cb.get(),0,nullptr,params.data(),0,0);
        std::ifstream f(dir/"inputs.bin",std::ios::binary);
        std::vector<char> data(N*16);
        ID3D11ShaderResourceView* r[13]={},*nulls[13]={};
        for(int k=0;k<5;k++){
            f.read(data.data(),data.size());if(!f)return 6;
            ctx->UpdateSubresource(inputs[k].b.get(),0,nullptr,data.data(),0,0);
            r[k]=inputs[k].srv.get();
        }
        upload(g,raw[0],dir/"depth.bin",16*N);
        upload(g,raw[1],dir/"normal.bin",16*N);
        upload(g,raw[2],dir/"hdr.bin",16*N);
        Buffer& now=obs[frame%2];
        r[6]=warm?obs[1-frame%2].srv.get():nullptr;
        r[7]=now.srv.get();
        if(motion && !screening && warm && name.rfind("synthetic/",0)!=0){
            upload(g,velocity,fs::path(argv[5])/"captured"/dir.filename()/"velocity.bin",16*N);
            r[9]=velocity.srv.get();
        }
        if(split && warm)r[8]=hdr[1-frame%2].srv.get();
        r[10]=raw[0].srv.get();r[11]=raw[1].srv.get();
        auto dispatch=[&](ID3D11ComputeShader* cs,UINT x,UINT y=1){
            ctx->CSSetShader(cs,nullptr,0);ctx->Dispatch(x,y,1);
        };
        auto dis=query(g,D3D11_QUERY_TIMESTAMP_DISJOINT);
        Ptr<ID3D11Query> q[6];for(auto& t:q)t=query(g,D3D11_QUERY_TIMESTAMP);
        const int variants=screening?1:motion?6:split?4:2,reps=screening?8:motion?12:split?8:6;
        fs::path dest=(screening || split)?fs::path(argv[4])/name:dir;
        fs::create_directories(dest);
        for(int rep=-1;rep<reps+int(split && !motion);rep++)for(int order=0;order<(rep==reps?2:variants);order++){
            bool diagnostic=rep==reps;
            int v=diagnostic?4+order:(order+frame+rep+1)%variants;
            UINT zero[4]={};
            u[0]=diagnostic?counts.uav.get():nullptr;
            if(diagnostic)ctx->ClearUnorderedAccessViewUint(u[0],zero);
            if(screening)QueryPerformanceCounter(&start);
            ctx->Begin(dis.get());ctx->End(q[0].get());
            ctx->CSSetShaderResources(0,5,r);ctx->CSSetShaderResources(10,2,r+10);
            ctx->CSSetUnorderedAccessViews(0,1,&now.uav.p,nullptr);
            dispatch(prep.get(),4*N/256);
            ctx->CSSetUnorderedAccessViews(0,1,empty,nullptr);
            ctx->End(q[1].get());
            ctx->CSSetShaderResources(6,4,r+6);
            ctx->CSSetUnorderedAccessViews(0,8,u,nullptr);
            ctx->ClearUnorderedAccessViewUint(u[1],clear);
            ctx->ClearUnorderedAccessViewUint(u[3],clear);
            // Warm seed colors come only from the previous observation.
            if(motion || (!split && !v) || !warm){
                ctx->ClearUnorderedAccessViewUint(u[2],clear);
                dispatch(validate.get(),N/256);
            }
            if(motion || (v!=0 && v!=4))dispatch(select.get(),80,45);
            ctx->End(q[2].get());
            int path=motion?3:v;
            dispatch(project[path].get(),4*N/widths[path],2);
            ctx->End(q[3].get());
            dispatch(motion && v?policies[v].get():resolve.get(),N/256);dispatch(compose.get(),N/256);
            ctx->CSSetUnorderedAccessViews(0,8,empty,nullptr);
            ctx->CSSetShaderResources(0,13,nulls);
            ctx->End(q[4].get());
            if(split){
                ctx->CopyResource(hdr[frame%2].b.get(),raw[2].b.get());
            }else{
                ctx->CSSetShaderResources(12,1,&raw[2].srv.p);
                ctx->CSSetUnorderedAccessViews(0,1,&now.uav.p,nullptr);
                dispatch(retain.get(),4*N/256);
                ctx->CSSetUnorderedAccessViews(0,1,empty,nullptr);
                ctx->CSSetShaderResources(12,1,nulls);
            }
            ctx->End(q[5].get());ctx->End(dis.get());
            if(screening)QueryPerformanceCounter(&finish);
            auto d=get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(g,dis.get());
            if(d.Disjoint)return 7;
            UINT64 t[6];for(int i=0;i<6;i++)t[i]=get<UINT64>(g,q[i].get());
            if(rep<0)continue;
            if(diagnostic){
                save(g,counts,dest/(order?"tiled.bin":"all.bin"));
                continue;
            }
            printf("%s,%d,%d,%d",name.c_str(),warm,rep,v);
            for(int i=1;i<=5;i++)printf(",%.8f",(t[i]-t[i-1])*1000./d.Frequency);
            printf(",%.8f",(t[5]-t[0])*1000./d.Frequency);
            if(screening)printf(",%.8f",(finish.QuadPart-start.QuadPart)*1000./frequency.QuadPart);
            puts("");fflush(stdout);
            if(screening){
                if(rep==reps-1){
                    save(g,out[5],dest/"hits.bin");
                    save(g,out[6],dest/"composite.bin");
                }
            }else if(split && rep==reps-1){
                save(g,out[5],dest/(std::to_string(v)+"-hits.bin"));
                save(g,out[6],dest/(std::to_string(v)+"-composite.bin"));
                if(!motion && v==1){
                    save(g,now,dest/"geometry.bin");
                    save(g,hdr[frame%2],dest/"color.bin");
                }
            }else if(!split && rep==5){
                save(g,out[5],dir/(v?"select-hits.bin":"seed-hits.bin"));
                save(g,out[6],dir/(v?"select-composite.bin":"seed-composite.bin"));
                if(v)save(g,now,dir/"snapshot.bin");
            }
        }
        frame++;
    }
    return frame?0:8;
}
