import {ChevronRight, CircleCheck, CircleHelp, OctagonAlert, TriangleAlert} from 'lucide-react';
import type {ModuleLevel, rankedModules} from './module-status';

const levels = {
  danger: {icon:OctagonAlert, label:'위험'},
  caution: {icon:TriangleAlert, label:'주의'},
  unknown: {icon:CircleHelp, label:'미확인'},
  normal: {icon:CircleCheck, label:'정상'},
};
type Modules = ReturnType<typeof rankedModules>;

export function ModuleLevelBadge({level}:{level:ModuleLevel}) {
  const {icon:Icon,label} = levels[level];
  return <span className="wb-level" data-level={level}><Icon size={15} aria-hidden="true"/>{label}</span>;
}

export default function ModuleList({modules,selectedId,onSelect}:{
  modules:Modules; selectedId?:string; onSelect:(deviceId:string)=>void;
}) {
  const normal = modules.filter(item => item.level === 'normal');
  const render = ({device,level,reason}:Modules[number]) => {
    const {moduleId,deviceId,equipmentId} = device;
    const label = moduleId ?? deviceId;
    const path = [equipmentId,deviceId].filter(Boolean).join(' / ');
    return <button type="button" className="wb-module" key={deviceId} data-level={level} title={path}
      aria-pressed={deviceId === selectedId} onClick={() => onSelect(deviceId)}>
      <span>
        <strong className="wb-mono">{label}</strong>
        {modules.some(item => item.device.deviceId !== deviceId && (item.device.moduleId ?? item.device.deviceId) === label) &&
          <span className="wb-mono">{deviceId}</span>}
        {level !== 'normal' && <span>{reason}</span>}
      </span>
      <ModuleLevelBadge level={level}/>
    </button>;
  };
  return <section className="wb-modules" aria-label="모듈 상태" lang="ko">
    <header><h2>모듈 상태</h2><span className="wb-mono">{modules.length}</span></header>
    {!modules.length && <p>모듈 수신 대기 중</p>}
    {modules.filter(item => item.level !== 'normal').map(render)}
    {!!normal.length && <details>
      <summary><ModuleLevelBadge level="normal"/><span className="wb-mono">{normal.length}</span>개 모듈
        <ChevronRight size={16} aria-hidden="true"/></summary>
      {normal.map(render)}
    </details>}
  </section>;
}
