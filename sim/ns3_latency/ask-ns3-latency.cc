// ASK 질의·응답 지연 측정 시나리오 (ns-3.49 + 5G-LENA v5.3)
//
// 5G-LENA 예제 cttc-nr-demo.cc 를 바탕으로 고쳐 만들었다.
// 기지국 1개(단일 셀)에 ASK 차량 단말, 작은 패킷 측정 단말, 배경 단말을 함께 둔다.
//
//   mode=capacity  배경 단말이 업링크·다운링크를 포화시켜 셀 최대 처리량을 잰다 (L0 셀 용량 정의)
//   mode=measure   ASK 트래픽 + 배경 부하에서 아래 네 가지를 잰다
//     1) 사진 업로드 완료 시간 (TCP, 애플리케이션 수준: 질의 발생 → 마지막 바이트 수신)
//     2) 그로부터 역산하는 실효 업링크 속도 (분석 스크립트에서 계산)
//     3) 작은 패킷(40바이트) 업링크 지연 (UDP)
//     4) 답(300바이트) 다운링크 단방향 지연과 손실 (UDP)
//
// 출력: <outDir>/<tag>_upl.csv, _probe.csv, _dl.csv, _meta.csv

#include "ns3/antenna-module.h"
#include "ns3/applications-module.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/nr-module.h"
#include "ns3/point-to-point-module.h"

#include <deque>
#include <fstream>
#include <map>
#include <vector>

using namespace ns3;

NS_LOG_COMPONENT_DEFINE("AskNs3Latency");

namespace
{

const uint16_t kUploadPort = 5000; // ASK 사진 업로드 (TCP, 원격 서버 쪽 포트)
const uint16_t kProbePort = 5001;  // 작은 패킷 업링크 (UDP)
const uint16_t kBgUlPort = 5002;   // 배경 업링크 (UDP)
const uint16_t kAnswerPort = 6000; // 답 다운링크 (UDP, 단말 쪽 포트)
const uint16_t kBgDlPort = 6001;   // 배경 다운링크 (UDP)

double g_warmup = 2.0;
double g_simTime = 32.0;

// ---------- 기록 ----------
struct Upload
{
    uint32_t ue;
    uint32_t bytes;
    double tStart;
    uint64_t endOffset; // 이 연결에서 누적 바이트가 이 값에 닿으면 업로드 완료
    double tEnd = -1.0;
};

std::vector<Upload> g_uploads;
std::map<uint32_t, std::deque<uint32_t>> g_pendingByUe; // ue → 아직 안 끝난 업로드 번호
std::map<Ipv4Address, uint32_t> g_ueByAddr;

struct UdpRec
{
    uint32_t ue;
    double tTx;
    double tRx = -1.0;
};

std::vector<UdpRec> g_probe;  // 작은 패킷: seq = 벡터 번호
std::vector<UdpRec> g_answer; // 답: seq = 벡터 번호
std::vector<uint32_t> g_sizes = {100000, 200000, 300000}; // 사진 크기 후보 [byte] (1 kB = 1000 B), 균등 선택

// 셀 용량 측정용 (워밍업 이후 받은 바이트)
uint64_t g_bgUlRxBytes = 0;
uint64_t g_bgDlRxBytes = 0;
uint64_t g_crowdTxBytes = 0; // 인파 밀집 배경 단말이 실제로 내보낸 바이트 (측정 창 안)
std::map<uint32_t, std::pair<uint64_t, uint64_t>> g_bgTs; // 0.1초 구간 → (UL 바이트, DL 바이트)

bool
InWindow(double t)
{
    return t >= g_warmup && t < g_simTime;
}

// ---------- 일반 UDP 송신기 (포아송 또는 고정 간격) ----------
class UdpSender : public Application
{
  public:
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("AskUdpSender").SetParent<Application>();
        return tid;
    }

    enum Kind
    {
        BACKGROUND,
        PROBE,
        ANSWER
    };

    void Setup(Address peer,
               uint32_t pktSize,
               double meanInterval,
               bool poisson,
               Kind kind,
               uint32_t ue,
               Ptr<RandomVariableStream> rv)
    {
        m_peer = peer;
        m_size = pktSize;
        m_mean = meanInterval;
        m_poisson = poisson;
        m_kind = kind;
        m_ue = ue;
        m_rv = rv;
    }

  private:
    void StartApplication() override
    {
        m_socket = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        m_socket->Bind();
        m_socket->Connect(m_peer);
        ScheduleNext(true);
    }

    void StopApplication() override
    {
        m_ev.Cancel();
        if (m_socket)
        {
            m_socket->Close();
        }
    }

    void ScheduleNext(bool first)
    {
        double gap;
        if (m_poisson)
        {
            gap = m_rv->GetValue() * m_mean; // m_rv: 평균 1의 지수분포
        }
        else
        {
            gap = first ? m_rv->GetValue() * m_mean : m_mean; // 첫 송신만 무작위 위상
        }
        m_ev = Simulator::Schedule(Seconds(gap), &UdpSender::Send, this);
    }

    void Send()
    {
        double now = Simulator::Now().GetSeconds();
        SeqTsHeader h;
        uint32_t seq = 0xFFFFFFFF;
        if (m_kind != BACKGROUND && InWindow(now))
        {
            auto& vec = (m_kind == PROBE) ? g_probe : g_answer;
            seq = vec.size();
            vec.push_back({m_ue, now});
        }
        h.SetSeq(seq);
        Ptr<Packet> p = Create<Packet>(m_size > h.GetSerializedSize() ? m_size - h.GetSerializedSize() : 0);
        p->AddHeader(h);
        m_socket->Send(p);
        ScheduleNext(false);
    }

    Ptr<Socket> m_socket;
    Address m_peer;
    uint32_t m_size = 0;
    double m_mean = 1.0;
    bool m_poisson = true;
    Kind m_kind = BACKGROUND;
    uint32_t m_ue = 0;
    Ptr<RandomVariableStream> m_rv;
    EventId m_ev;
};

// ---------- 인파 밀집 배경: 무작위 간격으로 파일을 UDP로 올림 ----------
class CrowdUploader : public Application
{
  public:
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("AskCrowdUploader").SetParent<Application>();
        return tid;
    }

    void Setup(Address peer,
               double meanGap,
               double minBytes,
               double maxBytes,
               double peakBps,
               Ptr<RandomVariableStream> expRv,
               Ptr<UniformRandomVariable> uniRv)
    {
        m_peer = peer;
        m_meanGap = meanGap;
        m_min = minBytes;
        m_max = maxBytes;
        m_peak = peakBps;
        m_exp = expRv;
        m_uni = uniRv;
    }

  private:
    void StartApplication() override
    {
        m_socket = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        m_socket->Bind();
        m_socket->Connect(m_peer);
        m_ev = Simulator::Schedule(Seconds(m_exp->GetValue() * m_meanGap), &CrowdUploader::NewFile, this);
    }

    void StopApplication() override
    {
        m_ev.Cancel();
        if (m_socket)
        {
            m_socket->Close();
        }
    }

    // 파일 하나를 최대 속도(m_peak)로 쪼개 보내고, 끝나면 무작위 간격 뒤 다음 파일
    void NewFile()
    {
        m_left = static_cast<uint32_t>(m_uni->GetValue(m_min, m_max));
        SendPkt();
    }

    void SendPkt()
    {
        const uint32_t sz = 1400;
        uint32_t n = std::min(sz, m_left);
        SeqTsHeader h;
        h.SetSeq(0xFFFFFFFF);
        Ptr<Packet> p = Create<Packet>(n > h.GetSerializedSize() ? n - h.GetSerializedSize() : 0);
        p->AddHeader(h);
        m_socket->Send(p);
        if (InWindow(Simulator::Now().GetSeconds()))
        {
            g_crowdTxBytes += n;
        }
        m_left -= n;
        if (m_left > 0)
        {
            m_ev = Simulator::Schedule(Seconds(n * 8.0 / m_peak), &CrowdUploader::SendPkt, this);
        }
        else
        {
            m_ev = Simulator::Schedule(Seconds(m_exp->GetValue() * m_meanGap), &CrowdUploader::NewFile, this);
        }
    }

    Ptr<Socket> m_socket;
    Address m_peer;
    double m_meanGap = 1.0;
    double m_min = 0;
    double m_max = 0;
    double m_peak = 1e6;
    uint32_t m_left = 0;
    Ptr<RandomVariableStream> m_exp;
    Ptr<UniformRandomVariable> m_uni;
    EventId m_ev;
};

// ---------- ASK 사진 업로드 (TCP 연결 하나를 유지하며 질의마다 사진을 씀) ----------
class PhotoUploader : public Application
{
  public:
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("AskPhotoUploader").SetParent<Application>();
        return tid;
    }

    void Setup(Address peer,
               uint32_t ue,
               double meanGap,
               Ptr<RandomVariableStream> expRv,
               Ptr<UniformRandomVariable> uniRv)
    {
        m_peer = peer;
        m_ue = ue;
        m_meanGap = meanGap;
        m_exp = expRv;
        m_uni = uniRv;
    }

  private:
    void StartApplication() override
    {
        m_socket = Socket::CreateSocket(GetNode(), TcpSocketFactory::GetTypeId());
        m_socket->Bind();
        m_socket->Connect(m_peer);
        m_socket->SetSendCallback(MakeCallback(&PhotoUploader::OnSendSpace, this));
        m_ev = Simulator::Schedule(Seconds(m_exp->GetValue() * m_meanGap), &PhotoUploader::NewQuery, this);
    }

    void StopApplication() override
    {
        m_ev.Cancel();
    }

    void NewQuery()
    {
        double now = Simulator::Now().GetSeconds();
        uint32_t k = g_sizes.size();
        uint32_t bytes = g_sizes[static_cast<uint32_t>(m_uni->GetValue(0, k)) % k];
        m_written += bytes;
        if (InWindow(now))
        {
            g_pendingByUe[m_ue].push_back(g_uploads.size());
            g_uploads.push_back({m_ue, bytes, now, m_written});
        }
        else
        {
            m_untracked.push_back(m_written); // 워밍업 중 질의: 누적 바이트 계산에만 쓰임
        }
        m_toSend += bytes;
        OnSendSpace(m_socket, m_socket->GetTxAvailable());
        m_ev = Simulator::Schedule(Seconds(m_exp->GetValue() * m_meanGap), &PhotoUploader::NewQuery, this);
    }

    void OnSendSpace(Ptr<Socket> s, uint32_t)
    {
        while (m_toSend > 0)
        {
            uint32_t avail = s->GetTxAvailable();
            if (avail == 0)
            {
                return;
            }
            uint32_t n = std::min<uint64_t>({m_toSend, avail, 65536});
            int sent = s->Send(Create<Packet>(n));
            if (sent <= 0)
            {
                return;
            }
            m_toSend -= sent;
        }
    }

    Ptr<Socket> m_socket;
    Address m_peer;
    uint32_t m_ue = 0;
    double m_meanGap = 1.0;
    uint64_t m_written = 0;
    uint64_t m_toSend = 0;
    std::vector<uint64_t> m_untracked;
    Ptr<RandomVariableStream> m_exp;
    Ptr<UniformRandomVariable> m_uni;
    EventId m_ev;
};

// ---------- 원격 서버 쪽 수신 ----------
std::map<Ptr<Socket>, std::pair<uint32_t, uint64_t>> g_conn; // 소켓 → (ue, 누적 바이트)

void
UploadRecv(Ptr<Socket> s)
{
    Ptr<Packet> p;
    auto& st = g_conn[s];
    while ((p = s->Recv()))
    {
        st.second += p->GetSize();
    }
    double now = Simulator::Now().GetSeconds();
    auto& dq = g_pendingByUe[st.first];
    while (!dq.empty() && g_uploads[dq.front()].endOffset <= st.second)
    {
        g_uploads[dq.front()].tEnd = now;
        dq.pop_front();
    }
}

void
UploadAccept(Ptr<Socket> s, const Address& from)
{
    Ipv4Address a = InetSocketAddress::ConvertFrom(from).GetIpv4();
    g_conn[s] = {g_ueByAddr.count(a) ? g_ueByAddr[a] : 0xFFFFFFFF, 0};
    s->SetRecvCallback(MakeCallback(&UploadRecv));
}

void
UdpRecv(Ptr<Socket> s)
{
    Ptr<Packet> p;
    Address from;
    double now = Simulator::Now().GetSeconds();
    uint16_t port = 0;
    Address local;
    s->GetSockName(local);
    port = InetSocketAddress::ConvertFrom(local).GetPort();
    while ((p = s->RecvFrom(from)))
    {
        SeqTsHeader h;
        uint32_t size = p->GetSize();
        p->RemoveHeader(h);
        if (port == kBgUlPort || port == kBgDlPort)
        {
            auto& b = g_bgTs[static_cast<uint32_t>(now * 10)];
            (port == kBgUlPort ? b.first : b.second) += size;
            if (now >= g_warmup && now < g_simTime)
            {
                (port == kBgUlPort ? g_bgUlRxBytes : g_bgDlRxBytes) += size;
            }
            continue;
        }
        uint32_t seq = h.GetSeq();
        auto& vec = (port == kProbePort) ? g_probe : g_answer;
        if (seq < vec.size() && vec[seq].tRx < 0)
        {
            vec[seq].tRx = now;
        }
    }
}

// 단일 셀에서 결과에 영향이 없는 신호를 걸러 계산량을 줄인다 (단말 300대 이상 조건용)
//  - 단말 → 단말 신호: 단일 셀 TDD에서 단말은 다른 단말의 업링크를 받지 않는다
//  - 다른 단말 앞으로 간 다운링크 데이터: 같은 셀의 OFDMA 자원블록은 겹치지 않아 간섭이 없다
//    (DL 제어 신호와 RNTI가 없는 프레임은 거르지 않는다)
uint32_t g_filterMode = 3; // 비트 1: 단말→단말, 비트 2: 다른 단말 앞 DL 데이터

class UeToUeFilter : public SpectrumTransmitFilter
{
  public:
    static TypeId GetTypeId()
    {
        static TypeId tid = TypeId("AskUeToUeFilter").SetParent<SpectrumTransmitFilter>();
        return tid;
    }

  protected:
    bool DoFilter(Ptr<const SpectrumSignalParameters> params, Ptr<const SpectrumPhy> rx) override
    {
        auto tx = DynamicCast<const NrSpectrumPhy>(params->txPhy);
        auto r = DynamicCast<const NrSpectrumPhy>(rx);
        if (!tx || !r)
        {
            return false;
        }
        if ((g_filterMode & 1) && !tx->IsGnb() && !r->IsGnb())
        {
            return true;
        }
        if ((g_filterMode & 2) && tx->IsGnb() && !r->IsGnb())
        {
            auto df = DynamicCast<const NrSpectrumSignalParametersDataFrame>(params);
            return df && df->rnti != 0 && df->rnti != r->GetRnti();
        }
        return false;
    }

    int64_t DoAssignStreams(int64_t) override
    {
        return 0;
    }
};

Ptr<Socket>
MakeUdpSink(Ptr<Node> n, uint16_t port)
{
    Ptr<Socket> s = Socket::CreateSocket(n, UdpSocketFactory::GetTypeId());
    s->Bind(InetSocketAddress(Ipv4Address::GetAny(), port));
    s->SetRecvCallback(MakeCallback(&UdpRecv));
    return s;
}

} // namespace

int
main(int argc, char* argv[])
{
    std::string mode = "measure"; // capacity | measure
    std::string tag = "test";
    std::string outDir = ".";
    uint32_t numAskUe = 30;
    uint32_t numProbeUe = 5;
    uint32_t numBgUe = 20;
    double lam = 11.0;          // ASK 질의 [건/s], 차량 단말에 나눠 줌
    double bgUlMbps = 0.0;      // 배경 업링크 총량 (L 조건)
    double bgDlMbps = 0.0;      // 배경 다운링크 총량
    bool crowd = false;         // 인파 밀집 조건: 배경 업링크를 파일 업로드로 만듦
    double crowdUlMbps = 0.0;   // 인파 밀집 배경 업링크 요청 총량
    bool qos = false;           // ASK 흐름에 5QI 79 (V2X 메시지) + QoS 스케줄러
    double probeInterval = 0.1; // 작은 패킷 간격 [s] (단말마다)
    double drain = 3.0;         // 측정 창 이후 마저 받는 시간 [s]
    double gnbTxPower = 35.0;   // [dBm] cttc-nr-demo 기본값 (TR 38.901 UMi)
    double ueTxPower = 23.0;    // [dBm] 3GPP 단말 전력 등급 3
    std::string pattern = "DL|DL|DL|S|UL|"; // DDDSU, S = DL 데이터 + UL 제어
    uint32_t rlcBuf = 2 * 1024 * 1024;
    uint32_t seed = 1;
    std::string sizesKb = "100,200,300";
    double rMin = 50.0, rMax = 300.0;
    int dedicated = -1; // -1: qos 를 따름. 0/1: 전용 흐름만 따로 켜고 끔 (진단용)
    bool tdma = true; // OFDMA는 포화 시 처리량이 무너지는 현상이 있어 TDMA를 쓴다 (README "바꾼 설정")

    CommandLine cmd(__FILE__);
    cmd.AddValue("mode", "capacity | measure", mode);
    cmd.AddValue("tag", "출력 파일 접두어", tag);
    cmd.AddValue("outDir", "출력 폴더", outDir);
    cmd.AddValue("numAskUe", "ASK 차량 단말 수", numAskUe);
    cmd.AddValue("numProbeUe", "작은 패킷 측정 단말 수", numProbeUe);
    cmd.AddValue("numBgUe", "배경 단말 수", numBgUe);
    cmd.AddValue("lam", "ASK 질의 도착률 [건/s]", lam);
    cmd.AddValue("bgUlMbps", "배경 업링크 총량 [Mbit/s]", bgUlMbps);
    cmd.AddValue("bgDlMbps", "배경 다운링크 총량 [Mbit/s]", bgDlMbps);
    cmd.AddValue("crowd", "인파 밀집 조건", crowd);
    cmd.AddValue("crowdUlMbps", "인파 밀집 배경 업링크 요청 총량 [Mbit/s]", crowdUlMbps);
    cmd.AddValue("qos", "ASK 흐름 우선순위 (5QI 79) + QoS 스케줄러", qos);
    cmd.AddValue("probeInterval", "작은 패킷 간격 [s]", probeInterval);
    cmd.AddValue("simTime", "측정 창 끝 [s]", g_simTime);
    cmd.AddValue("warmup", "워밍업 [s]", g_warmup);
    cmd.AddValue("drain", "측정 창 이후 수신 대기 [s]", drain);
    cmd.AddValue("gnbTxPower", "기지국 송신 전력 [dBm]", gnbTxPower);
    cmd.AddValue("ueTxPower", "단말 송신 전력 [dBm]", ueTxPower);
    cmd.AddValue("pattern", "TDD 패턴", pattern);
    cmd.AddValue("rlcBuf", "RLC 송신 버퍼 [byte]", rlcBuf);
    cmd.AddValue("seed", "시드 (RngRun)", seed);
    cmd.AddValue("sizesKb", "사진 크기 후보 [kB], 쉼표로 구분 (균등 선택)", sizesKb);
    cmd.AddValue("filter", "결과에 영향 없는 신호 거르기 (계산량 절감, 비트 1·2)", g_filterMode);
    cmd.AddValue("dedicated", "ASK 전용 QoS 흐름 (-1: qos 를 따름)", dedicated);
    cmd.AddValue("tdma", "TDMA 스케줄러 사용 (false 면 OFDMA)", tdma);
    cmd.AddValue("rMin", "단말 최소 거리 [m]", rMin);
    cmd.AddValue("rMax", "단말 최대 거리 [m]", rMax);
    cmd.Parse(argc, argv);

    g_sizes.clear();
    {
        std::stringstream ss(sizesKb);
        std::string tok;
        while (std::getline(ss, tok, ','))
        {
            g_sizes.push_back(static_cast<uint32_t>(std::stod(tok) * 1000));
        }
    }
    RngSeedManager::SetSeed(20261218);
    RngSeedManager::SetRun(seed);

    Config::SetDefault("ns3::NrRlcUm::MaxTxBufferSize", UintegerValue(rlcBuf));
    // 5G-LENA 표의 5QI 79 지연 예산이 5ms로 들어 있어(TS 23.501은 50ms) PDCP 폐기가 QoS 조건만
    // 불리하게 만든다. 조건을 같게 하려고 PDCP 폐기를 모두 끈다. 손실은 RLC 버퍼 넘침으로만 생긴다
    Config::SetDefault("ns3::NrRlcUm::EnablePdcpDiscarding", BooleanValue(false));
    Config::SetDefault("ns3::TcpSocket::SndBufSize", UintegerValue(4 * 1024 * 1024));
    Config::SetDefault("ns3::TcpSocket::RcvBufSize", UintegerValue(4 * 1024 * 1024));
    Config::SetDefault("ns3::TcpSocket::SegmentSize", UintegerValue(1400));

    const bool capacity = (mode == "capacity");
    if (capacity)
    {
        numAskUe = 0;
        numProbeUe = 0;
    }

    // ---------- 노드와 배치: 기지국 (0,0,10m), 단말 1.5m, 50~300m 균등 ----------
    NodeContainer gnbNodes;
    gnbNodes.Create(1);
    NodeContainer askUes, probeUes, bgUes, allUes;
    askUes.Create(numAskUe);
    probeUes.Create(numProbeUe);
    bgUes.Create(numBgUe);
    allUes.Add(askUes);
    allUes.Add(probeUes);
    allUes.Add(bgUes);

    MobilityHelper mob;
    mob.SetMobilityModel("ns3::ConstantPositionMobilityModel");
    Ptr<ListPositionAllocator> gnbPos = CreateObject<ListPositionAllocator>();
    gnbPos->Add(Vector(0, 0, 10));
    mob.SetPositionAllocator(gnbPos);
    mob.Install(gnbNodes);

    Ptr<UniformRandomVariable> posRv = CreateObject<UniformRandomVariable>();
    posRv->SetStream(1);
    Ptr<ListPositionAllocator> uePos = CreateObject<ListPositionAllocator>();
    for (uint32_t i = 0; i < allUes.GetN(); ++i)
    {
        // 면적 기준 균등이 아니라 거리 기준 균등 (지시서: 50~300m 사이에 균등 배치)
        double r = posRv->GetValue(rMin, rMax);
        double th = posRv->GetValue(0.0, 2 * M_PI);
        uePos->Add(Vector(r * std::cos(th), r * std::sin(th), 1.5));
    }
    mob.SetPositionAllocator(uePos);
    mob.Install(allUes);

    // ---------- NR 설정 ----------
    Ptr<NrPointToPointEpcHelper> epc = CreateObject<NrPointToPointEpcHelper>();
    Ptr<IdealBeamformingHelper> bf = CreateObject<IdealBeamformingHelper>();
    Ptr<NrHelper> nr = CreateObject<NrHelper>();
    nr->SetBeamformingHelper(bf);
    nr->SetEpcHelper(epc);

    // n78: 3.5GHz, 100MHz, 반송파 1개, BWP 1개
    CcBwpCreator ccBwpCreator;
    CcBwpCreator::SimpleOperationBandConf bandConf(3.5e9, 100e6, 1);
    OperationBandInfo band = ccBwpCreator.CreateOperationBandContiguousCc(bandConf);

    Ptr<NrChannelHelper> ch = CreateObject<NrChannelHelper>();
    ch->ConfigureFactories("UMi", "Default", "ThreeGpp"); // 3GPP UMi-StreetCanyon, LoS/NLoS 기본 모델
    ch->SetChannelConditionModelAttribute("UpdatePeriod", TimeValue(MilliSeconds(0)));
    ch->AssignChannelsToBands({band});
    BandwidthPartInfoPtrVector allBwps = CcBwpCreator::GetAllBwps({band});
    for (const auto& bwp : allBwps)
    {
        bwp.get()->GetChannel()->AddSpectrumTransmitFilter(CreateObject<UeToUeFilter>());
    }

    bf->SetAttribute("BeamformingMethod", TypeIdValue(DirectPathBeamforming::GetTypeId()));
    epc->SetAttribute("S1uLinkDelay", TimeValue(MilliSeconds(0)));

    nr->SetUeAntennaAttribute("NumRows", UintegerValue(2));
    nr->SetUeAntennaAttribute("NumColumns", UintegerValue(4));
    nr->SetUeAntennaAttribute("AntennaElement", PointerValue(CreateObject<IsotropicAntennaModel>()));
    nr->SetGnbAntennaAttribute("NumRows", UintegerValue(4));
    nr->SetGnbAntennaAttribute("NumColumns", UintegerValue(8));
    nr->SetGnbAntennaAttribute("AntennaElement", PointerValue(CreateObject<IsotropicAntennaModel>()));

    nr->SetGnbPhyAttribute("Numerology", UintegerValue(1));
    nr->SetGnbPhyAttribute("Pattern", StringValue(pattern));
    nr->SetGnbPhyAttribute("TxPower", DoubleValue(gnbTxPower));
    nr->SetUePhyAttribute("TxPower", DoubleValue(ueTxPower));

    if (tdma)
    {
        nr->SetSchedulerTypeId(qos ? NrMacSchedulerTdmaQos::GetTypeId() : NrMacSchedulerTdmaPF::GetTypeId());
    }
    else
    {
        nr->SetSchedulerTypeId(qos ? NrMacSchedulerOfdmaQos::GetTypeId() : NrMacSchedulerOfdmaPF::GetTypeId());
    }

    NetDeviceContainer gnbDev = nr->InstallGnbDevice(gnbNodes, allBwps);
    NetDeviceContainer askDev = nr->InstallUeDevice(askUes, allBwps);
    NetDeviceContainer probeDev = nr->InstallUeDevice(probeUes, allBwps);
    NetDeviceContainer bgDev = nr->InstallUeDevice(bgUes, allBwps);
    NetDeviceContainer ueDevs;
    ueDevs.Add(askDev);
    ueDevs.Add(probeDev);
    ueDevs.Add(bgDev);
    nr->AssignStreams(gnbDev, 100);
    nr->AssignStreams(ueDevs, 1000);

    auto [remoteHost, remoteAddr] = epc->SetupRemoteHost("100Gb/s", 2500, Seconds(0.0));

    InternetStackHelper internet;
    internet.Install(allUes);
    Ipv4InterfaceContainer askIf = epc->AssignUeIpv4Address(askDev);
    Ipv4InterfaceContainer probeIf = epc->AssignUeIpv4Address(probeDev);
    Ipv4InterfaceContainer bgIf = epc->AssignUeIpv4Address(bgDev);
    nr->AttachToClosestGnb(ueDevs, gnbDev);

    for (uint32_t i = 0; i < askUes.GetN(); ++i)
    {
        g_ueByAddr[askIf.GetAddress(i)] = i;
    }

    // QoS 조건: ASK 흐름(업로드·작은 패킷·답)을 5QI 79 전용 흐름으로 분류
    if (dedicated == 1 || (dedicated < 0 && qos))
    {
        NrQosFlow askFlow(NrQosFlow::NGBR_V2X);
        Ptr<NrQosRule> rule = Create<NrQosRule>();
        NrQosRule::PacketFilter up;
        up.direction = NrQosRule::BIDIRECTIONAL;
        up.remotePortStart = kUploadPort;
        up.remotePortEnd = kProbePort; // 업로드(TCP 데이터·ACK)와 작은 패킷
        rule->Add(up);
        NrQosRule::PacketFilter ans;
        ans.direction = NrQosRule::DOWNLINK;
        ans.localPortStart = kAnswerPort;
        ans.localPortEnd = kAnswerPort;
        rule->Add(ans);
        nr->ActivateDedicatedQosFlow(askDev, askFlow, rule);
        nr->ActivateDedicatedQosFlow(probeDev, askFlow, rule);
    }

    // ---------- 응용 ----------
    const double tAppStart = 0.5;
    auto expRv = [](int64_t stream) {
        Ptr<ExponentialRandomVariable> e = CreateObject<ExponentialRandomVariable>();
        e->SetAttribute("Mean", DoubleValue(1.0));
        e->SetStream(stream);
        return e;
    };
    auto uniRv = [](int64_t stream) {
        Ptr<UniformRandomVariable> u = CreateObject<UniformRandomVariable>();
        u->SetStream(stream);
        return u;
    };
    int64_t stream = 10000;

    // 원격 서버 수신
    Ptr<Socket> upListen = Socket::CreateSocket(remoteHost, TcpSocketFactory::GetTypeId());
    upListen->Bind(InetSocketAddress(Ipv4Address::GetAny(), kUploadPort));
    upListen->Listen();
    upListen->SetAcceptCallback(MakeNullCallback<bool, Ptr<Socket>, const Address&>(),
                                MakeCallback(&UploadAccept));
    MakeUdpSink(remoteHost, kProbePort);
    MakeUdpSink(remoteHost, kBgUlPort);

    // ASK 차량 단말: 사진 업로드 + 답 수신
    for (uint32_t i = 0; i < askUes.GetN(); ++i)
    {
        Ptr<PhotoUploader> up = CreateObject<PhotoUploader>();
        auto e = expRv(stream++);
        auto u = uniRv(stream++);
        up->Setup(InetSocketAddress(remoteAddr, kUploadPort), i, numAskUe / lam, e, u);
        askUes.Get(i)->AddApplication(up);
        up->SetStartTime(Seconds(tAppStart));

        MakeUdpSink(askUes.Get(i), kAnswerPort);
        Ptr<UdpSender> ans = CreateObject<UdpSender>();
        ans->Setup(InetSocketAddress(askIf.GetAddress(i), kAnswerPort), 300, numAskUe / lam, true,
                   UdpSender::ANSWER, i, expRv(stream++));
        remoteHost->AddApplication(ans);
        ans->SetStartTime(Seconds(tAppStart));
    }

    // 작은 패킷 측정 단말
    for (uint32_t i = 0; i < probeUes.GetN(); ++i)
    {
        Ptr<UdpSender> pr = CreateObject<UdpSender>();
        Ptr<UniformRandomVariable> ph = uniRv(stream++);
        pr->Setup(InetSocketAddress(remoteAddr, kProbePort), 40, probeInterval, false, UdpSender::PROBE,
                  1000 + i, ph);
        probeUes.Get(i)->AddApplication(pr);
        pr->SetStartTime(Seconds(tAppStart));
    }

    // 배경 단말
    double bgUlTotal = bgUlMbps, bgDlTotal = bgDlMbps;
    if (capacity)
    {
        bgUlTotal = 300.0; // 포화 (최대 처리량보다 충분히 큼)
        bgDlTotal = 800.0;
    }
    for (uint32_t i = 0; i < bgUes.GetN(); ++i)
    {
        MakeUdpSink(bgUes.Get(i), kBgDlPort);
        if (crowd)
        {
            // 파일 크기 0.3~3MB 균등 (평균 1.65MB), 단말 최대 올림 속도 20Mbit/s
            double meanBytes = 1.65e6, peak = 20e6;
            double perUe = crowdUlMbps * 1e6 / numBgUe; // bit/s
            double meanGap = std::max(0.01, meanBytes * 8 / perUe - meanBytes * 8 / peak);
            Ptr<CrowdUploader> cu = CreateObject<CrowdUploader>();
            auto e = expRv(stream++);
            auto u = uniRv(stream++);
            cu->Setup(InetSocketAddress(remoteAddr, kBgUlPort), meanGap, 0.3e6, 3.0e6, peak, e, u);
            bgUes.Get(i)->AddApplication(cu);
            cu->SetStartTime(Seconds(tAppStart));
        }
        else if (bgUlTotal > 0)
        {
            Ptr<UdpSender> ul = CreateObject<UdpSender>();
            ul->Setup(InetSocketAddress(remoteAddr, kBgUlPort), 1400, 1400 * 8 / (bgUlTotal * 1e6 / numBgUe),
                      !capacity, UdpSender::BACKGROUND, 0, expRv(stream++));
            bgUes.Get(i)->AddApplication(ul);
            ul->SetStartTime(Seconds(tAppStart));
        }
        if (bgDlTotal > 0)
        {
            Ptr<UdpSender> dl = CreateObject<UdpSender>();
            dl->Setup(InetSocketAddress(bgIf.GetAddress(i), kBgDlPort), 1400, 1400 * 8 / (bgDlTotal * 1e6 / numBgUe),
                      !capacity, UdpSender::BACKGROUND, 0, expRv(stream++));
            remoteHost->AddApplication(dl);
            dl->SetStartTime(Seconds(tAppStart));
        }
    }

    // 측정 창이 끝나면 새 트래픽은 멈추고 drain 동안 남은 패킷을 받는다
    for (uint32_t i = 0; i < remoteHost->GetNApplications(); ++i)
    {
        remoteHost->GetApplication(i)->SetStopTime(Seconds(g_simTime));
    }
    for (uint32_t n = 0; n < allUes.GetN(); ++n)
    {
        for (uint32_t i = 0; i < allUes.Get(n)->GetNApplications(); ++i)
        {
            allUes.Get(n)->GetApplication(i)->SetStopTime(Seconds(g_simTime));
        }
    }

    Simulator::Stop(Seconds(g_simTime + drain));
    Simulator::Run();

    // ---------- 출력 ----------
    double win = g_simTime - g_warmup;
    std::ofstream meta(outDir + "/" + tag + "_meta.csv");
    meta << "key,value\n";
    meta << "mode," << mode << "\nseed," << seed << "\nnum_ask_ue," << numAskUe << "\nnum_probe_ue,"
         << numProbeUe << "\nnum_bg_ue," << numBgUe << "\nlam," << lam << "\nbg_ul_mbps," << bgUlTotal
         << "\nbg_dl_mbps," << bgDlTotal << "\ncrowd," << crowd << "\ncrowd_ul_mbps," << crowdUlMbps
         << "\nsizes_kb," << sizesKb << "\nqos," << qos << "\npattern," << pattern << "\nwarmup," << g_warmup << "\nsim_time," << g_simTime
         << "\ncrowd_ul_tx_mbps," << g_crowdTxBytes * 8.0 / win / 1e6 << "\nsched,"
         << (tdma ? "Tdma" : "Ofdma") << (qos ? "Qos" : "PF") << "\ndedicated_flow,"
         << (dedicated == 1 || (dedicated < 0 && qos)) << "\nbg_ul_rx_mbps," << g_bgUlRxBytes * 8.0 / win / 1e6 << "\nbg_dl_rx_mbps,"
         << g_bgDlRxBytes * 8.0 / win / 1e6 << "\n";
    meta.close();

    std::ofstream ft(outDir + "/" + tag + "_bgts.csv");
    ft << "t,ul_mbps,dl_mbps\n";
    for (auto& [k, v] : g_bgTs)
    {
        ft << k / 10.0 << "," << v.first * 8.0 / 0.1 / 1e6 << "," << v.second * 8.0 / 0.1 / 1e6 << "\n";
    }
    ft.close();

    if (!capacity)
    {
        std::ofstream fu(outDir + "/" + tag + "_upl.csv");
        fu << "ue,bytes,t_start,t_end\n";
        for (auto& u : g_uploads)
        {
            fu << u.ue << "," << u.bytes << "," << u.tStart << "," << u.tEnd << "\n";
        }
        std::ofstream fp(outDir + "/" + tag + "_probe.csv");
        fp << "ue,t_tx,t_rx\n";
        for (auto& r : g_probe)
        {
            fp << r.ue << "," << r.tTx << "," << r.tRx << "\n";
        }
        std::ofstream fd(outDir + "/" + tag + "_dl.csv");
        fd << "ue,t_tx,t_rx\n";
        for (auto& r : g_answer)
        {
            fd << r.ue << "," << r.tTx << "," << r.tRx << "\n";
        }
    }
    std::cout << "done " << tag << " ul_rx=" << g_bgUlRxBytes * 8.0 / win / 1e6
              << " dl_rx=" << g_bgDlRxBytes * 8.0 / win / 1e6 << " uploads=" << g_uploads.size() << std::endl;

    Simulator::Destroy();
    return 0;
}
