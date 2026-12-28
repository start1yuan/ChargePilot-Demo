import { MapContainer, TileLayer, CircleMarker, Popup } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';
import type { Station } from './Workspace';

export default function StationMap({ stations }: { stations: Station[] }) {
  return <MapContainer center={[39.908, 116.402]} zoom={13} scrollWheelZoom={false} className="station-map">
    <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png" />
    {stations.filter(s => s.latitude && s.longitude && s.simulated).map(s => <CircleMarker key={s.id} center={[Number(s.latitude), Number(s.longitude)]} radius={10} pathOptions={{ color: '#087b53', fillColor: '#4cbe8a', fillOpacity: .8 }}>
      <Popup><strong>{s.display_name}</strong><br />模拟坐标 · WGS84<br />{s.charging_gun_num}个虚拟充电枪</Popup>
    </CircleMarker>)}
  </MapContainer>;
}
