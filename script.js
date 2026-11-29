
const distanceElement = document.getElementById("distance");
const roadStatusElement = document.getElementById("roadStatus");
const deviceStatusElement = document.getElementById("deviceStatus");
const lastUpdateElement = document.getElementById("lastUpdate");
const alertBox = document.getElementById("alertBox");

const labels = [];
const distances = [];

const chart = new Chart(
    document.getElementById("distanceChart"),
    {
        type: "line",
        data: {
            labels: labels,
            datasets: [{
                label: "Distance (cm)",
                data: distances,
                borderColor: "#38d9f5",
                backgroundColor: "rgba(56, 217, 245, 0.12)",
                borderWidth: 3,
                fill: true,
                tension: 0.35
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
                x: {
                    ticks: { color: "#a9bbcf" },
                    grid: { color: "#20384f" }
                },
                y: {
                    beginAtZero: true,
                    ticks: { color: "#a9bbcf" },
                    grid: { color: "#20384f" }
                }
            },
            plugins: {
                legend: {
                    labels: { color: "#ffffff" }
                }
            }
        }
    }
);

async function updateDashboard() {
    try {
        const response = await fetch("/api/latest");
        if (!response.ok) throw new Error("Server error");

        const data = await response.json();

        if (data.distance === null || data.distance === undefined) {
            distanceElement.innerHTML = '-- <small>cm</small>';
            roadStatusElement.textContent = "Waiting";
            deviceStatusElement.textContent = "Offline";
            lastUpdateElement.textContent = "--";
            alertBox.textContent = "Waiting for real sensor data from Arduino and ESP8266.";
            return;
        }

        const distance = Number(data.distance);

        if (!Number.isFinite(distance)) {
            throw new Error("Invalid sensor reading");
        }

        distanceElement.innerHTML = `${distance.toFixed(1)} <small>cm</small>`;
        roadStatusElement.textContent = data.status || "Reading received";
        deviceStatusElement.textContent = data.device || "Connected";
        lastUpdateElement.textContent = data.time || "Just now";

        alertBox.textContent =
            data.status === "Possible pothole"
                ? "Warning: Possible road depression detected. Please inspect the location."
                : "Reading received. No threshold warning.";

        const now = new Date().toLocaleTimeString();

        labels.push(now);
        distances.push(distance);

        if (labels.length > 20) {
            labels.shift();
            distances.shift();
        }

        chart.update();
    } catch (error) {
        deviceStatusElement.textContent = "Connection error";
        alertBox.textContent = "Could not receive readings from the website server.";
    }
}

updateDashboard();
setInterval(updateDashboard, 2000);
