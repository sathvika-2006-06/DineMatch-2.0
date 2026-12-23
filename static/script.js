// ================= DineMatch Global JavaScript =================

function showToast(message, type = 'info') {
    const toast = document.createElement('div');
    toast.className = 'dm-toast';

    const icons = {
        success: '✅',
        danger: '❌',
        warning: '⚠️',
        info: '💡'
    };

    toast.innerHTML = `
        <div class="d-flex align-items-center gap-2">
            <span>${icons[type] || icons.info}</span>
            <span>${message}</span>
        </div>
    `;

    document.body.appendChild(toast);

    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(15px)';

        setTimeout(() => toast.remove(), 250);
    }, 3500);
}

function formatCurrency(amount) {
    return '₹' + Number(amount).toFixed(2);
}

function formatList(value) {
    try {
        const arr = JSON.parse(value);
        return Array.isArray(arr) ? arr.join(', ') : value;
    } catch {
        return value;
    }
}

async function apiRequest(url, options = {}) {
    try {
        const response = await fetch(url, {
            headers: {
                'Content-Type': 'application/json',
                ...(options.headers || {})
            },
            ...options
        });

        let data = {};

        try {
            data = await response.json();
        } catch {
            data = {};
        }

        if (!response.ok && !data.error) {
            data.error = `Request failed (${response.status})`;
        }

        return data;

    } catch (error) {
        console.error(error);
        return {
            error: 'Unable to connect to the server.'
        };
    }
}

function postJSON(url, body) {
    return apiRequest(url, {
        method: 'POST',
        body: JSON.stringify(body)
    });
}

const API = {

    createGroup(groupName, creatorName, memberCount, location) {
        return postJSON('/create_group', {
            group_name: groupName,
            creator_name: creatorName,
            member_count: memberCount,
            location: location,
            occasion: document.getElementById('groupOccasion')?.value || 'Casual outing'
        });
    },

    joinGroup(groupCode, name) {
        return postJSON('/join_group', {
            group_code: groupCode,
            name: name
        });
    },

    submitPreferences(data) {
        return postJSON('/preferences', data);
    },

    submitVote(groupId, memberId, restaurantId) {
        return postJSON(`/group/${groupId}/vote`, {
            member_id: memberId,
            restaurant_id: restaurantId
        });
    },

    splitBill(total, members, tip = 0) {
        return postJSON('/split_bill', {
            total,
            members,
            tip
        });
    },

    setPaybackProfile(name) {
        return postJSON('/api/payback-profile', { name });
    },

    createBill(data) {
        return postJSON('/api/bills', data);
    },

    getBills(groupId) {
        return apiRequest(groupId ? `/api/bills?group_id=${groupId}` : '/api/bills');
    },

    getReminders() {
        return apiRequest('/api/reminders');
    },

    markBillPaid(billId, participantId, amount) {
        return postJSON(`/api/bills/${billId}/participants/${participantId}/mark-paid`,
            amount === undefined ? {} : { amount });
    },

    confirmBillPayment(billId, participantId) {
        return postJSON(`/api/bills/${billId}/participants/${participantId}/confirm`, {});
    },

    getVotes(groupId) {
        return apiRequest(`/api/group/${groupId}/votes`);
    },

    getMembersCount(groupId) {
        return apiRequest(`/api/group/${groupId}/members-count`);
    }
};

function startPolling(callback, intervalMs) {

    let timer = null;

    async function tick() {
        await callback();
    }

    function start() {
        if (timer) return;

        tick();
        timer = setInterval(tick, intervalMs);
    }

    function stop() {
        if (!timer) return;

        clearInterval(timer);
        timer = null;
    }

    document.addEventListener('visibilitychange', () => {

        if (document.hidden) {
            stop();
        } else {
            start();
        }

    });

    if (!document.hidden) {
        start();
    }

    return stop;
}


// ================= SHARE GROUP =================

function shareGroup(code) {

    const shareData = {
        title: 'Join my DineMatch group',
        text: `Join my DineMatch food group using code ${code}`,
        url: window.location.origin + '/join_group'
    };

    if (navigator.share) {

        navigator.share(shareData)
            .then(() => showToast('Group shared!', 'success'))
            .catch(() => {});

    } else {

        navigator.clipboard.writeText(
            `Join my DineMatch group: ${code}`
        );

        showToast('Group code copied!', 'success');
    }
}


// ================= COPY CODE =================

function copyGroupCode(code) {

    navigator.clipboard.writeText(code);

    showToast('Group code copied to clipboard!', 'success');
}


// ================= QR CODE =================

function generateQR(code) {

    const element = document.getElementById('qrCode');

    if (!element || typeof QRCode === 'undefined') {
        return;
    }

    element.innerHTML = '';

    new QRCode(element, {
        text: window.location.origin + '/join_group?code=' + code,
        width: 180,
        height: 180,
        colorDark: '#171717',
        colorLight: '#ffffff'
    });
}


// ================= FORM BUTTON LOADER =================

function setButtonLoading(button, loading, originalText = '') {

    if (!button) return;

    if (loading) {

        button.disabled = true;
        button.dataset.originalText = button.innerHTML;

        button.innerHTML =
            '<span class="loading me-2"></span> Processing...';

    } else {

        button.disabled = false;

        button.innerHTML =
            button.dataset.originalText || originalText;
    }
}


// ================= INIT =================

document.addEventListener('DOMContentLoaded', () => {

    document.querySelectorAll('.reveal').forEach((element, index) => {

        element.style.animationDelay =
            `${index * 0.06}s`;

    });

    // Automatically fill join code from URL.
    const params = new URLSearchParams(window.location.search);

    const code = params.get('code');

    const input = document.getElementById('groupCode');

    if (code && input) {
        input.value = code.toUpperCase();
    }
});


window.API = API;
window.showToast = showToast;
window.formatCurrency = formatCurrency;
window.formatList = formatList;
window.startPolling = startPolling;
window.shareGroup = shareGroup;
window.copyGroupCode = copyGroupCode;
window.generateQR = generateQR;
window.setButtonLoading = setButtonLoading;
