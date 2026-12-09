import { useEffect, useState } from 'react';

import CompaniesPage from './CompaniesPage';
import CalculationPage from './CalculationPage';
import InsuranceConversationPage from './InsuranceConversationPage';
import ProductsPage from './ProductsPage';
import ReportsPage from './ReportsPage';
import ReviewPage from './ReviewPage';
import SchedulesPage from './SchedulesPage';
import TasksPage from './TasksPage';

interface Health {
  status: string;
  service: string;
  version: string;
  timestamp: string;
}

interface SystemInfo {
  service: string;
  version: string;
  node?: string;
  python?: string;
  uptimeSeconds: number;
}

type View =
  | 'overview'
  | 'companies'
  | 'tasks'
  | 'products'
  | 'calculation'
  | 'review'
  | 'reports'
  | 'settings';

function readStoredToken(key: string): string {
  try {
    return sessionStorage.getItem(key) ?? '';
  } catch {
    return '';
  }
}

export default function App() {
  const isInsuranceConversation = /^\/insurance\/?$/.test(window.location.pathname);
  const pageTitle = isInsuranceConversation ? '保险 Agent 对话' : '保险产品数据中台';
  const [view, setView] = useState<View>('overview');
  const tokenKey = isInsuranceConversation ? 'baoxian.insurance.token' : 'baoxian.token';
  const tokenLabel = isInsuranceConversation ? '保险客户端令牌' : '内部访问令牌';
  const [token, setToken] = useState(() => readStoredToken(tokenKey));
  const [health, setHealth] = useState<Health | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);

  useEffect(() => {
    try {
      sessionStorage.setItem(tokenKey, token);
    } catch {
      // 会话存储不可用时仅保留当前页面状态
    }
  }, [token, tokenKey]);

  useEffect(() => {
    document.title = pageTitle;
    if (isInsuranceConversation) return;
    let active = true;

    void fetch('/health')
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return (await response.json()) as Health;
      })
      .then((data) => {
        if (active) {
          setHealth(data);
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setHealthError(error instanceof Error ? error.message : '未知错误');
        }
      });

    return () => {
      active = false;
    };
  }, [isInsuranceConversation, pageTitle]);

  async function checkAuth() {
    setSystem(null);
    setAuthError(null);

    try {
      const response = await fetch('/api/system', {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });

      if (!response.ok) {
        setAuthError(
          response.status === 401
            ? '未授权：令牌缺失或无效'
            : `请求失败：HTTP ${response.status}`,
        );
        return;
      }

      setSystem((await response.json()) as SystemInfo);
    } catch (error) {
      setAuthError(error instanceof Error ? error.message : '请求失败');
    }
  }

  return (
    <main>
      <header className="app-header">
        <div>
          <h1>{pageTitle}</h1>
          {!isInsuranceConversation && <p className="subtitle">P1/P2 信息接入与资料获取 · 首轮内部环境</p>}
        </div>
        <label className="token-field">
          <span className="muted">{tokenLabel}</span>
          <input
            value={token}
            onChange={(event) => setToken(event.target.value)}
            type="password"
            autoComplete="off"
            aria-label={tokenLabel}
          />
        </label>
      </header>

      {isInsuranceConversation ? <>
        <nav className="tabs"><a href="/">返回数据中台</a></nav>
        <InsuranceConversationPage token={token} key={token} />
      </> : <>
      <nav className="tabs">
        <a href="/insurance">保险 Agent 对话</a>
        <button
          type="button"
          className={view === 'overview' ? 'active' : ''}
          onClick={() => setView('overview')}
        >
          概览
        </button>
        <button
          type="button"
          className={view === 'companies' ? 'active' : ''}
          onClick={() => setView('companies')}
        >
          公司
        </button>
        <button
          type="button"
          className={view === 'tasks' ? 'active' : ''}
          onClick={() => setView('tasks')}
        >
          任务
        </button>
        <button
          type="button"
          className={view === 'products' ? 'active' : ''}
          onClick={() => setView('products')}
        >
          产品
        </button>
        <button
          type="button"
          className={view === 'calculation' ? 'active' : ''}
          onClick={() => setView('calculation')}
        >
          测算
        </button>
        <button
          type="button"
          className={view === 'review' ? 'active' : ''}
          onClick={() => setView('review')}
        >
          待确认
        </button>
        <button
          type="button"
          className={view === 'reports' ? 'active' : ''}
          onClick={() => setView('reports')}
        >
          报告
        </button>
        <button
          type="button"
          className={view === 'settings' ? 'active' : ''}
          onClick={() => setView('settings')}
        >
          设置
        </button>
      </nav>

      {view === 'overview' ? (
        <>
          <section>
            <h2>API 状态</h2>
            {health ? (
              <p className="ok">
                服务 {health.service} · 版本 {health.version} · {health.status}
              </p>
            ) : healthError ? (
              <p className="error">无法连接 API：{healthError}</p>
            ) : (
              <p>检查中…</p>
            )}
          </section>

          <section>
            <h2>内部认证</h2>
            <button type="button" onClick={() => void checkAuth()}>
              检查认证
            </button>
            {system && (
              <p className="ok">
                已认证：{system.service} · {system.python ? `Python ${system.python}` : `Node ${system.node ?? '未知'}`} · 运行{' '}
                {system.uptimeSeconds}s
              </p>
            )}
            {authError && <p className="error">{authError}</p>}
          </section>
        </>
      ) : view === 'companies' ? (
        <CompaniesPage token={token} />
      ) : view === 'tasks' ? (
        <TasksPage token={token} />
      ) : view === 'products' ? (
        <ProductsPage token={token} />
      ) : view === 'calculation' ? (
        <CalculationPage token={token} />
      ) : view === 'review' ? (
        <ReviewPage token={token} />
      ) : view === 'reports' ? (
        <ReportsPage token={token} />
      ) : (
        <SchedulesPage token={token} />
      )}
      </>}
    </main>
  );
}
