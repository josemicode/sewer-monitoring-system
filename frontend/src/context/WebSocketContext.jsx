import React, { createContext, useState, useEffect, useContext, useRef } from 'react';
import { useAuth } from './AuthContext';

const WebSocketContext = createContext(null);

export const WebSocketProvider = ({ children }) => {
    const { user } = useAuth();
    const [lastMessage, setLastMessage] = useState(null);
    const [sensors, setSensors] = useState({});
    const [isConnected, setIsConnected] = useState(false);

    // Initialize alerts from localStorage
    const [alerts, setAlerts] = useState(() => {
        try {
            const saved = localStorage.getItem('sensor_alerts');
            return saved ? JSON.parse(saved) : [];
        } catch {
            return [];
        }
    });

    // Initialize thresholds from localStorage or default
    const [thresholds, setThresholds] = useState(() => {
        try {
            const saved = localStorage.getItem('sensor_thresholds');
            return saved ? JSON.parse(saved) : {
                'sensor_0': 28.0,
                'sensor_1': 28.0,
                'sensor_2': 28.0,
                'sensor_3': 28.0
            };
        } catch {
            return {
                'sensor_0': 28.0,
                'sensor_1': 28.0,
                'sensor_2': 28.0,
                'sensor_3': 28.0
            };
        }
    });

    const updateThreshold = (sensorId, value) => {
        setThresholds(prev => {
            const newThresholds = { ...prev, [sensorId]: parseFloat(value) };
            localStorage.setItem('sensor_thresholds', JSON.stringify(newThresholds));
            return newThresholds;
        });
    };

    const acknowledgeAlert = (timestamp, sensorId) => {
        setAlerts(prev => {
            const newAlerts = prev.map(a =>
                (a.timestamp === timestamp && a.sensor_id === sensorId)
                    ? { ...a, acknowledged: true }
                    : a
            );
            localStorage.setItem('sensor_alerts', JSON.stringify(newAlerts));
            return newAlerts;
        });
    };

    const ws = useRef(null);
    const thresholdsRef = useRef(thresholds);

    // Keep ref in sync with state for use in event listener
    useEffect(() => {
        thresholdsRef.current = thresholds;
    }, [thresholds]);

    useEffect(() => {
        if (!user) {
            return;
        }

        let isActive = true;
        let reconnectTimer = null;

        const connect = () => {
            if (!isActive) return;
            const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws';
            const socket = new WebSocket(`${protocol}://${window.location.hostname}:8000/ws`);
            ws.current = socket;

            socket.onopen = () => {
                console.log('WebSocket Connected');
                setIsConnected(true);
            };

            socket.onmessage = (event) => {
                try {
                    let data = JSON.parse(event.data);

                    // Use Ref to get latest thresholds
                    const currentThresholds = thresholdsRef.current;
                    const userThreshold = currentThresholds[data.sensor_id] ?? 28.0;
                    const isUserAlert = data.value > userThreshold;

                    // Override data properties with client-side logic
                    data = {
                        ...data,
                        is_alert: isUserAlert,
                        threshold: userThreshold
                    };

                    setLastMessage(data);

                    // Update sensor state
                    setSensors((prev) => ({
                        ...prev,
                        [data.sensor_id]: {
                            value: data.value,
                            timestamp: data.timestamp || new Date().toISOString(),
                            is_alert: isUserAlert,
                            threshold: userThreshold
                        },
                    }));

                    // Handle Alerts
                    if (isUserAlert) {
                        const alertData = { ...data, is_alert: true, threshold: userThreshold, acknowledged: false };
                        setAlerts((prev) => {
                            // Prevent duplicates
                            const isDuplicate = prev.some(a =>
                                a.sensor_id === alertData.sensor_id &&
                                a.timestamp === alertData.timestamp
                            );

                            if (isDuplicate) return prev;

                            // Avoid duplicate alerts for the same sensor if very close in time? 
                            // For now, I'll insert on the front. We can filter in UI (or not).
                            const newAlerts = [alertData, ...prev].slice(0, 50); // Keep last 50
                            localStorage.setItem('sensor_alerts', JSON.stringify(newAlerts));
                            return newAlerts;
                        });
                    }

                } catch (err) {
                    console.error('Error parsing WS message:', err);
                }
            };

            socket.onclose = () => {
                if (!isActive || ws.current !== socket) return;
                console.log('WebSocket Disconnected');
                setIsConnected(false);
                reconnectTimer = setTimeout(connect, 3000);
            };

            socket.onerror = (error) => {
                console.error('WebSocket Error:', error);
                socket.close();
            };
        };

        connect();

        return () => {
            isActive = false;
            if (reconnectTimer) clearTimeout(reconnectTimer);
            if (ws.current) {
                ws.current.onclose = null;
                ws.current.onerror = null;
                ws.current.close();
                ws.current = null;
            }
        };
    }, [user]);

    return (
        <WebSocketContext.Provider value={{ lastMessage, sensors, isConnected, alerts, thresholds, updateThreshold, acknowledgeAlert }}>
            {children}
        </WebSocketContext.Provider>
    );
};

// eslint-disable-next-line react-refresh/only-export-components
export const useWebSocket = () => useContext(WebSocketContext);
