#include "fixture_gpu.h"

// One current producer and one retained frame. The explicit-copy comparison
// owns separate destinations, so a repeat never overwrites its own history.
struct Planes {
    Buffer depth,normal,color,receiver;
    void create(Gpu& g) {
        for(auto* p:{&depth,&normal,&color})p->create(g,4*N,4,false);
        receiver.create(g,N,16,false);
    }
    void capture(ID3D11DeviceContext* c,Planes& s,bool tiles) {
        c->CopyResource(depth.b.get(),s.depth.b.get());
        c->CopyResource(normal.b.get(),s.normal.b.get());
        if(!tiles)c->CopyResource(receiver.b.get(),s.receiver.b.get());
        c->CopyResource(color.b.get(),s.color.b.get());
    }
};

int main(int argc,char** argv){
    if(argc!=5 || getenv("SSR_WARP"))return 2;
    fs::path shader=argv[1],root=argv[2],dest=argv[4];
    bool planes=shader.filename()=="planes.hlsl";
    bool mixed=shader.filename()=="mixed.hlsl";
    bool tiles=mixed || planes || shader.filename()=="tiles.hlsl";
    Gpu g;g.Init();auto c=g.ctx.get();
    Ptr<IDXGIDevice> dx;Check(g.dev->QueryInterface(__uuidof(IDXGIDevice),(void**)dx.put()),"dxgi");
    Ptr<IDXGIAdapter> adapter;Check(dx->GetAdapter(adapter.put()),"adapter");
    DXGI_ADAPTER_DESC desc;adapter->GetDesc(&desc);
    std::fwprintf(stderr,L"Adapter %ls\n",desc.Description);
    if(!wcsstr(desc.Description,L"9070 XT"))return 3;
    auto validate=g.LoadCs(shader,"validate"),classify=g.LoadCs(shader,"classify");
    auto expand=g.LoadCs(shader,"expandTiles"),args=g.LoadCs(shader,"dispatchArgs");
    auto project=g.LoadCs(shader,"projectHistory"),finish=g.LoadCs(shader,"resolveHistory");
    Ptr<ID3D11ComputeShader> projectOld,projectNow;
    if(mixed)projectNow=g.LoadCs(shader.parent_path()/"planes.hlsl","projectHistory");
    if(planes || mixed)projectOld=g.LoadCs(shader.parent_path()/"prior.hlsl","projectHistory");
    Planes producer[2],backup[2];
    for(int k=0;k<2;k++){producer[k].create(g);backup[k].create(g);}
    Buffer input[5],out[8],mask[2];
    if(tiles)for(auto& b:mask)b.create(g,64800,4,false);
    UINT lengths[]={tiles?1u:4*N,N,4*N,N,4,N,N,tiles?64800u:7200u};
    ID3D11UnorderedAccessView* u[8],*empty[8]={};
    for(int k=0;k<8;k++){
        if(k<5 && k!=3)input[k].create(g,N,16,false);
        out[k].create(g,lengths[k],k==5||k==6?16:4,true,k==4);
        u[k]=out[k].uav.get();
    }
    Ptr<ID3D11Buffer> cb,prior,indirect;
    D3D11_BUFFER_DESC d={416,D3D11_USAGE_DEFAULT,D3D11_BIND_CONSTANT_BUFFER};
    Check(g.dev->CreateBuffer(&d,nullptr,cb.put()),"params");
    d.ByteWidth=16;
    Check(g.dev->CreateBuffer(&d,nullptr,prior.put()),"prior");
    d.BindFlags=0;d.MiscFlags=D3D11_RESOURCE_MISC_DRAWINDIRECT_ARGS;
    Check(g.dev->CreateBuffer(&d,nullptr,indirect.put()),"indirect");
    c->CSSetConstantBuffers(0,1,&cb.p);c->CSSetConstantBuffers(1,1,&prior.p);
    UINT clear[]={~0u,~0u,~0u,~0u},zero[4]={};
    auto dis=query(g,D3D11_QUERY_TIMESTAMP_DISJOINT);
    Ptr<ID3D11Query> q[6];for(auto& t:q)t=query(g,D3D11_QUERY_TIMESTAMP);
    auto dispatch=[&](ID3D11ComputeShader* cs,UINT x,UINT y=1){
        c->CSSetShader(cs,nullptr,0);c->Dispatch(x,y,1);
    };
    float prevPlane[4]={};
    std::ifstream list(argv[3]);std::string name;int frame=0;
    while(std::getline(list,name)){
        bool reset=name=="reset/7632",zoom=name=="zoom/7632";
        bool recovery=name=="recover/7633" || name=="return/7633";
        auto dir=root/(reset||zoom?"captured/7632":recovery?"captured/7633":name);
        auto params=ReadAll(dir/"params.bin");if(params.size()!=416)return 4;
        bool warm=params[332]!=0;
        if(!frame && warm)return 5;
        if(reset || zoom){
            int k=reset?16:22;
            float a;memcpy(&a,params.data()+4*k,4);
            a=reset?a+10:a*2;memcpy(params.data()+160+4*k,&a,4);
        }
        c->UpdateSubresource(cb.get(),0,nullptr,params.data(),0,0);
        c->UpdateSubresource(prior.get(),0,nullptr,prevPlane,0,0);
        memcpy(prevPlane,params.data()+336,16);
        auto& now=producer[frame%2];
        ID3D11ShaderResourceView* r[13]={},*none[13]={};
        std::ifstream f(dir/"inputs.bin",std::ios::binary);
        std::vector<char> data(N*16);
        for(int k=0;k<5;k++){
            f.read(data.data(),data.size());if(!f)return 6;
            auto& target=k==3?now.receiver:input[k];
            c->UpdateSubresource(target.b.get(),0,nullptr,data.data(),0,0);
            r[k]=target.srv.get();
        }
        upload(g,now.depth,dir/"depth.bin",16*N);
        upload(g,now.normal,dir/"normal.bin",16*N);
        upload(g,now.color,dir/"hdr.bin",16*N);
        r[10]=now.depth.srv.get();r[11]=now.normal.srv.get();
        fs::path path=dest/name;fs::create_directories(path);
        for(int rep=-1;rep<12;rep++)for(int order=0;order<2;order++){
            int v=order^((frame+rep+1)&1);
            auto& old=(v?producer:backup)[1-frame%2];
            r[5]=warm?(tiles?mask[1-frame%2].srv.get():old.receiver.srv.get()):nullptr;
            r[8]=warm?old.depth.srv.get():nullptr;
            r[9]=warm?old.normal.srv.get():nullptr;
            r[12]=warm?old.color.srv.get():nullptr;
            c->Begin(dis.get());c->End(q[0].get());
            c->CSSetShaderResources(0,13,r);
            c->CSSetUnorderedAccessViews(0,8,u,nullptr);
            c->ClearUnorderedAccessViewUint(u[4],zero);
            for(int k:{1,2,3})c->ClearUnorderedAccessViewUint(u[k],clear);
            dispatch(classify.get(),80,45);
            dispatch(expand.get(),5,45);
            c->End(q[1].get());
            dispatch(validate.get(),N/256);
            if(planes || (mixed && warm)){
                c->End(q[2].get());
                dispatch(mixed?projectNow.get():project.get(),4*N/64);
                if(warm)dispatch(projectOld.get(),4*N/64);
            }else{
                dispatch(args.get(),1);
                c->CSSetUnorderedAccessViews(4,1,empty,nullptr);
                c->CopyResource(indirect.get(),out[4].b.get());
                c->CSSetUnorderedAccessViews(4,1,u+4,nullptr);
                c->End(q[2].get());
                c->CSSetShader(project.get(),nullptr,0);
                c->DispatchIndirect(indirect.get(),0);
            }
            c->End(q[3].get());
            dispatch(finish.get(),N/256);
            c->CSSetUnorderedAccessViews(0,8,empty,nullptr);
            c->CSSetShaderResources(0,13,none);
            c->End(q[4].get());
            if(tiles)c->CopyResource(mask[frame%2].b.get(),out[7].b.get());
            if(!v)backup[frame%2].capture(c,now,tiles);
            c->End(q[5].get());c->End(dis.get());
            auto clock=get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(g,dis.get());
            if(clock.Disjoint || !clock.Frequency)return 7;
            UINT64 t[6];for(int k=0;k<6;k++)t[k]=get<UINT64>(g,q[k].get());
            if(rep<0)continue;
            printf("%s,%d,%d",name.c_str(),v,rep);
            for(int k=1;k<=5;k++)printf(",%.8f",(t[k]-t[k-1])*1000./clock.Frequency);
            printf(",%.8f\n",(t[5]-t[0])*1000./clock.Frequency);fflush(stdout);
            if(rep==11)for(int k:{4,5,6})save(g,out[k],path/(std::to_string(v)+(k==4?"-args.bin":k==5?"-hits.bin":"-composite.bin")));
        }
        frame++;
    }
    return frame?0:8;
}
