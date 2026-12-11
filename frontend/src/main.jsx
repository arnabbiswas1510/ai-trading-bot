import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App.jsx'
import ManualOrders from './components/ManualOrders.jsx'
import './index.css'

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    {window.location.pathname.replace(/\/+$/, '') === '/manual' ? <ManualOrders /> : <App />}
  </React.StrictMode>,
)
