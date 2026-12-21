#include "gpu_base.h"
#include <dxgi1_4.h>
constexpr UINT N=1280*720, Slots=2097152;
struct Buffer {
    Ptr<ID3D11Buffer> b;
    Ptr<ID3D11ShaderResourceView> srv;
    Ptr<ID3D11UnorderedAccessView> uav;
    void create(Gpu& g,UINT count,UINT stride,bool write,bool raw=false,const void* data=nullptr) {
        D3D11_BUFFER_DESC d={count*stride,D3D11_USAGE_DEFAULT,
            UINT(write?D3D11_BIND_UNORDERED_ACCESS:D3D11_BIND_SHADER_RESOURCE),0,
            UINT(raw?D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS:D3D11_RESOURCE_MISC_BUFFER_STRUCTURED),
            raw?0:stride};
        D3D11_SUBRESOURCE_DATA init={data,0,0};
        Check(g.dev->CreateBuffer(&d,data?&init:nullptr,b.put()),"buffer");
        if(write) {
            D3D11_UNORDERED_ACCESS_VIEW_DESC v={};
            v.Format=raw?DXGI_FORMAT_R32_TYPELESS:DXGI_FORMAT_UNKNOWN;
            v.ViewDimension=D3D11_UAV_DIMENSION_BUFFER;
            v.Buffer.NumElements=count;v.Buffer.Flags=raw?D3D11_BUFFER_UAV_FLAG_RAW:0;
            Check(g.dev->CreateUnorderedAccessView(b.get(),&v,uav.put()),"uav");
        } else Check(g.dev->CreateShaderResourceView(b.get(),nullptr,srv.put()),"srv");
    }
};
static Ptr<ID3D11Query> query(Gpu& g,D3D11_QUERY kind) {
    Ptr<ID3D11Query> q;D3D11_QUERY_DESC d={kind,0};
    Check(g.dev->CreateQuery(&d,q.put()),"query");return q;
}
template<class T> T get(Gpu&g,ID3D11Query*q) {
    T v{}; HRESULT hr;
    while((hr=g.ctx->GetData(q,&v,sizeof(v),0))==S_FALSE)Sleep(0);
    Check(hr,"query result");return v;
}
static void save(Gpu&g,Buffer&b,const fs::path&path) {
    D3D11_BUFFER_DESC d;b.b->GetDesc(&d);d.Usage=D3D11_USAGE_STAGING;d.BindFlags=0;
    d.MiscFlags=0;d.StructureByteStride=0;d.CPUAccessFlags=D3D11_CPU_ACCESS_READ;
    Ptr<ID3D11Buffer> staging;Check(g.dev->CreateBuffer(&d,nullptr,staging.put()),"staging");
    g.ctx->CopyResource(staging.get(),b.b.get());
    D3D11_MAPPED_SUBRESOURCE m{};Check(g.ctx->Map(staging.get(),0,D3D11_MAP_READ,0,&m),"map");
    std::ofstream out(path,std::ios::binary);out.write((char*)m.pData,d.ByteWidth);
    g.ctx->Unmap(staging.get(),0);
}
int main(int argc,char**argv) {
    if(argc<4)return 2;
    const auto bytes=ReadAll(fs::path(argv[3])/"params.bin").size();
    const bool hybrid=bytes==592;
    const bool hidden=bytes==592+32*160;
    const bool nativeMode=hidden || hybrid || bytes==416;
    Gpu g;g.Init();
    Ptr<IDXGIDevice> dx;Check(g.dev->QueryInterface(__uuidof(IDXGIDevice),(void**)dx.put()),"dxgi");
    Ptr<IDXGIAdapter> adapter;Check(dx->GetAdapter(adapter.put()),"adapter");
    DXGI_ADAPTER_DESC desc;adapter->GetDesc(&desc);
    std::fwprintf(stderr,L"Adapter: %ls dedicated bytes %llu\n",desc.Description,(unsigned long long)desc.DedicatedVideoMemory);
    Ptr<IDXGIAdapter3> a3;adapter->QueryInterface(__uuidof(IDXGIAdapter3),(void**)a3.put());
    const char* names[]={"validate","choose","update","projectHistory","resolveHistory","compact","dispatchArgs","trace","compose"};
    Ptr<ID3D11ComputeShader> cs[9];for(int i=0;i<9;i++)cs[i]=g.LoadCs(argv[1],names[i]);
    Ptr<ID3D11ComputeShader> persistent[8];
    Buffer ring[2], residual;
    if(hidden)for(auto& slot:ring)slot.create(g,4*N,16,false);
    if(hybrid) {
        for(int i=0;i<8;i++)persistent[i]=g.LoadCs(fs::path(argv[1]).parent_path()/"cache-material.hlsl",names[i]);
        for(auto& slot:ring)slot.create(g,4*N,16,false);
        residual.create(g,N,16,false);
    }
    Buffer wr[8];wr[0].create(g,nativeMode&&!hybrid&&!hidden?1:Slots,hidden?32:48,true);wr[1].create(g,nativeMode&&!hybrid&&!hidden?N:Slots,4,true);
    wr[2].create(g,nativeMode?4*N:N,4,true);wr[3].create(g,N,4,true);
    wr[4].create(g,4,4,true,true);wr[5].create(g,N,16,true);wr[6].create(g,N,16,true);wr[7].create(g,hidden?N:262144,4,true);
    Ptr<ID3D11Buffer> indirect;D3D11_BUFFER_DESC argd={16,D3D11_USAGE_DEFAULT,0,0,D3D11_RESOURCE_MISC_DRAWINDIRECT_ARGS,0};
    Check(g.dev->CreateBuffer(&argd,nullptr,indirect.put()),"indirect");
    UINT zero[4]={}, maxval[4]={~0u,~0u,~0u,~0u};
    g.ctx->ClearUnorderedAccessViewUint(wr[0].uav.get(),zero);g.ctx->ClearUnorderedAccessViewUint(wr[7].uav.get(),zero);
    ID3D11UnorderedAccessView* uavs[8];for(int i=0;i<8;i++)uavs[i]=wr[i].uav.get();
    Buffer previous;previous.create(g,N,16,false);
    for(int f=3;f<argc;f++) {
        fs::path dir=argv[f];auto data=ReadAll(dir/"inputs.bin");auto cb=ReadAll(dir/"params.bin");
        if(data.size()!=5ull*N*16||cb.size()!=(hidden?5712:hybrid?592:nativeMode?416:352)){fprintf(stderr,"bad input size %zu %zu\n",data.size(),cb.size());return 2;}
        Buffer rd[5];ID3D11ShaderResourceView* srvs[10]={};
        srvs[5]=previous.srv.get();
        Buffer native[2];
        if(nativeMode) {
            auto oldNative=ReadAll(dir/(hybrid||hidden?"snapshot.bin":"old-native.bin"));
            auto newNative=ReadAll(dir/"new-native.bin");
            if(oldNative.size()!=4ull*N*16||newNative.size()!=4ull*N*16)return 2;
            native[0].create(g,4*N,16,false,false,oldNative.data());
            native[1].create(g,4*N,16,false,false,newNative.data());
            srvs[6]=native[0].srv.get();
            srvs[7]=native[1].srv.get();
            if(hybrid||hidden) {
                srvs[6]=f>3?ring[(f-4)%2].srv.get():nullptr;
                srvs[8]=f>4?ring[(f-5)%2].srv.get():nullptr;
            }
        }
        for(int i=0;i<5;i++){rd[i].create(g,N,16,false,false,data.data()+size_t(i)*N*16);srvs[i]=rd[i].srv.get();}
        Ptr<ID3D11Buffer> constants;D3D11_BUFFER_DESC cd={UINT(cb.size()),D3D11_USAGE_IMMUTABLE,D3D11_BIND_CONSTANT_BUFFER,0,0,0};
        D3D11_SUBRESOURCE_DATA cdata={cb.data(),0,0};Check(g.dev->CreateBuffer(&cd,&cdata,constants.put()),"constants");
        auto dis=query(g,D3D11_QUERY_TIMESTAMP_DISJOINT);Ptr<ID3D11Query> q[12];for(auto& t:q)t=query(g,D3D11_QUERY_TIMESTAMP);
        g.ctx->Begin(dis.get());g.ctx->End(q[0].get());
        ID3D11Buffer* c=constants.get();
        g.ctx->CSSetConstantBuffers(0,1,&c);
        auto boundary=query(g,D3D11_QUERY_TIMESTAMP);
        if(hybrid) {
            g.ctx->CSSetShaderResources(0,6,srvs);
            g.ctx->ClearUnorderedAccessViewUint(wr[1].uav.get(),maxval);
            g.ctx->ClearUnorderedAccessViewUint(wr[2].uav.get(),zero);
            g.ctx->ClearUnorderedAccessViewUint(wr[4].uav.get(),zero);
            for(int i=0;i<8;i++) {
                g.ctx->CSSetUnorderedAccessViews(0,8,uavs,nullptr);
                g.ctx->CSSetShader(persistent[i].get(),nullptr,0);
                if(i==3)g.ctx->ClearUnorderedAccessViewUint(wr[1].uav.get(),maxval);
                if(i==7)g.ctx->DispatchIndirect(indirect.get(),0);
                else g.ctx->Dispatch(i==6?1:((i==2||i==3)?Slots:N)/256,1,1);
                ID3D11UnorderedAccessView* none[8]={};
                g.ctx->CSSetUnorderedAccessViews(0,8,none,nullptr);
                if(i==6)g.ctx->CopyResource(indirect.get(),wr[4].b.get());
            }
            g.ctx->CopyResource(residual.b.get(),wr[5].b.get());
            srvs[9]=residual.srv.get();
        }
        g.ctx->End(boundary.get());
        g.ctx->ClearUnorderedAccessViewUint(wr[1].uav.get(),maxval);
        g.ctx->ClearUnorderedAccessViewUint(wr[2].uav.get(),nativeMode?maxval:zero);
        if(nativeMode)g.ctx->ClearUnorderedAccessViewUint(wr[3].uav.get(),maxval);g.ctx->ClearUnorderedAccessViewUint(wr[4].uav.get(),zero);
        g.ctx->CSSetShaderResources(0,10,srvs);
        for(int i=0;i<9;i++) {
            g.ctx->CSSetUnorderedAccessViews(0,8,uavs,nullptr);
            g.ctx->CSSetShader(cs[i].get(),nullptr,0);
            if(i==3)g.ctx->ClearUnorderedAccessViewUint(wr[1].uav.get(),maxval);
            if(hidden && i==5)g.ctx->ClearUnorderedAccessViewUint(wr[7].uav.get(),maxval);
            if(hidden && i==1)g.ctx->Dispatch(4*N/256,1,1);
            else if(hidden && i==5)g.ctx->Dispatch(Slots/256,1,1);
            else if(i==7)g.ctx->DispatchIndirect(indirect.get(),0);
            else g.ctx->Dispatch(i==6?1:(i==3&&nativeMode?8*N:((i==2||i==3)?Slots:N))/256,1,1);
            ID3D11UnorderedAccessView* none[8]={};g.ctx->CSSetUnorderedAccessViews(0,8,none,nullptr);
            g.ctx->End(q[i+1].get());
            if(i==6)g.ctx->CopyResource(indirect.get(),wr[4].b.get());
        }
        g.ctx->End(q[10].get());ID3D11ShaderResourceView* none[10]={};g.ctx->CSSetShaderResources(0,10,none);
        if(hybrid||hidden)g.ctx->CopyResource(ring[(f-3)%2].b.get(),native[0].b.get());
        g.ctx->CopyResource(previous.b.get(),hidden?wr[5].b.get():rd[3].b.get());g.ctx->End(q[11].get());g.ctx->End(dis.get());
        auto d=get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(g,dis.get());
        if(d.Disjoint){fprintf(stderr,"disjoint timestamps\n");return 3;}
        UINT64 t[12];for(int i=0;i<12;i++)t[i]=get<UINT64>(g,q[i].get());
        auto start=get<UINT64>(g,boundary.get());
        double cacheMs=double(start-t[0])*1000/d.Frequency;
        auto ms=[&](int i){return double(t[i+1]-t[i])*1000/d.Frequency;};
        DXGI_QUERY_VIDEO_MEMORY_INFO mem{};if(a3.get())a3->QueryVideoMemoryInfo(0,DXGI_MEMORY_SEGMENT_GROUP_LOCAL,&mem);
        printf("{\"frame\":\"%s\",\"persistent_ms\":%.5f,\"validate_ms\":%.5f,\"choose_ms\":%.5f,\"update_ms\":%.5f,\"project_ms\":%.5f,\"resolve_history_ms\":%.5f,\"compact_ms\":%.5f,\"args_ms\":%.5f,\"trace_copy_ms\":%.5f,\"compose_ms\":%.5f,\"snapshot_ms\":%.5f,\"total_ms\":%.5f,\"local_usage\":%llu}\n",
            dir.filename().string().c_str(),cacheMs,ms(0)-cacheMs,ms(1),ms(2),ms(3),ms(4),ms(5),ms(6),ms(7),ms(8),ms(10),double(t[11]-t[0])*1000/d.Frequency,(unsigned long long)mem.CurrentUsage);fflush(stdout);

        fs::path out=fs::path(argv[2])/dir.filename();fs::create_directories(out);
        if(std::getenv("SSR_CACHE_DUMP"))save(g,wr[0],out/"cache.bin");save(g,wr[5],out/"hits.bin");save(g,wr[6],out/"composite.bin");save(g,wr[4],out/"args.bin");
    }
}
