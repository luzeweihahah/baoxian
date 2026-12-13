export type Delivery = {
  label: string; state: string; ready: boolean; sourceId?: string; version?: string;
  productEdition?: string; bundle?: string; url?: string; development: string;
};
export type Summary = {error?: string; counts: Record<string, number>; pointerCount: number;
  available: number; candidateAvailable: number; release: string;
  mapped: (Delivery & {id:number;name:string})[]};
export function DeliveryStatus({info, detail}: {info?: Delivery; detail?: boolean}) {
  if (!info) return null;
  return <div className="muted">
    <div>开发试算 · {info.development}</div>
    <div>本机演示 · {info.ready && info.url
       ? <a href={info.url} target="_blank" rel="noreferrer">{info.label} ↗</a>
       : info.label + (info.bundle ? '（未就绪）' : '')}</div>
    {detail && info.sourceId && <div>来源 {info.sourceId} · {info.version}
      {info.productEdition && ' · 产品版次 ' + info.productEdition.slice(0,12)}
      {info.bundle && ' · 封包 ' + info.bundle.slice(0,12)}</div>}
  </div>;
}
export function DeliverySummary({data}: {data?: Summary}) {
  if (!data) return null;
  if (data.error) return <p role="alert">{data.error}</p>;
  const {counts, release, available, candidateAvailable, pointerCount, mapped} = data;
  return <section className="detail" aria-label="本机演示范围">
    <strong>本机演示 · {release}</strong>
    <p>正式可访问 {available} / {counts.published} 款　候选可访问 {candidateAvailable} / {counts.candidate} 款（待独立验收）　待接入 {counts.pending} 款</p>
    <p className="muted">开发库发布指针 {pointerCount} 个。资料接入、开发试算和正式发布分别统计。销售状态为采集快照。</p>
    {mapped.map(r => <p key={r.id}>来源号映射 · {r.url ? <a href={r.url}>{r.name}</a> : r.name} · #{r.id} · {r.sourceId}</p>)}
  </section>;
}
