import React, { useState, useEffect } from 'react';
import styles from './AlertModal.module.css';

const AlertModal = ({ message }) => {
    const [hiddenMessage, setHiddenMessage] = useState(null);
    const visible = Boolean(message) && message !== hiddenMessage;

    useEffect(() => {
        if (!message) return;
        const timer = setTimeout(() => setHiddenMessage(message), 5000);
        return () => clearTimeout(timer);
    }, [message]);

    if (!visible) return null;

    return (
        <div className={styles.modal}>
            <div className={styles.content}>
                <div className={styles.icon}>⚠️</div>
                <div className={styles.details}>
                    <h3>Alert Triggered!</h3>
                    <p>
                        <strong>{message.sensor_id}</strong> exceeded threshold
                    </p>
                    <div className={styles.values}>
                        <span>Value: {message.value?.toFixed(2)}</span>
                        <span>Threshold: {message.threshold}</span>
                    </div>
                </div>
                <button onClick={() => setHiddenMessage(message)} className={styles.close}>
                    ×
                </button>
            </div>
        </div>
    );
};

export default AlertModal;
