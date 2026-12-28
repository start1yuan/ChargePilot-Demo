import React from 'react';
import ReactDOM from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import App from './App';
import './style.css';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={{ token: {
      colorPrimary: '#087b53', borderRadius: 9, fontSize: 16,
      fontFamily: 'Inter, "Segoe UI", "Microsoft YaHei", sans-serif',
    } }}><App /></ConfigProvider>
  </React.StrictMode>,
);
