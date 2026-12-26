import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import './styles.css';
import App from './App';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ConfigProvider
      locale={zhCN}
      theme={{
        components: {
          Card: { borderRadiusLG: 14, headerFontSize: 16 },
          Menu: { itemBg: 'transparent', itemSelectedBg: '#e6eeff', itemSelectedColor: '#205bd7', itemHeight: 44 },
          Table: { headerBg: '#f7f9fc', rowHoverBg: '#f7faff' },
          Button: { primaryShadow: 'none' },
        },
        token: {
          colorPrimary: '#285edc',
          colorText: '#1c2b42',
          colorTextSecondary: '#64738a',
          colorBorderSecondary: '#e5eaf2',
          colorBorder: '#dce3ed',
          colorBgLayout: '#fff',
          controlHeight: 36,
          borderRadius: 8,
          fontFamily:
            "'Inter', -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif",
        },
      }}
    >
      <App />
    </ConfigProvider>
  </StrictMode>,
);
