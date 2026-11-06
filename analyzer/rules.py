def calculate_comfort(sensors):
    """
    Calculate environmental comfort indexes at the room/apartment level.
    Returns: (comfort_score, details_dict) or (None, {})
    """
    details = {}
    score = 0.0
    components = 0
    
    # 1. Thermal Comfort (Temperature and Humidity)
    if "temperature" in sensors and "humidity" in sensors:
        temp = sensors["temperature"]
        hum = sensors["humidity"]
        
        # Ideal: 21-24C, 40-60%
        temp_score = 100 - min(abs(temp - 22.5) * 10, 100)
        hum_score = 100 - min(abs(hum - 50) * 2, 100)
        
        thermal = (temp_score * 0.7) + (hum_score * 0.3)
        details["thermal"] = thermal
        score += thermal
        components += 1
        
    # 2. Indoor Air Quality (IAQ) (CO2, PM2.5, PM10)
    if "co2" in sensors or "pm2_5" in sensors or "pm10" in sensors:
        co2 = sensors.get("co2", 500.0)
        # Ideal: < 800ppm. Poor > 1500ppm
        if co2 < 800:
            co2_score = 100.0
        else:
            co2_score = max(0.0, 100.0 - ((co2 - 800.0) / 10.0))

        if "pm2_5" in sensors or "pm10" in sensors:
            pm25 = float(sensors.get("pm2_5", 8.0))
            pm10 = float(sensors.get("pm10", 15.0))
            pm25_pen = max(0.0, (pm25 - 15.0) * 1.5)
            pm10_pen = max(0.0, (pm10 - 30.0) * 0.8)
            pm_score = max(0.0, 100.0 - max(pm25_pen, pm10_pen))
            details["pm_iaq"] = pm_score
            iaq = min(co2_score, pm_score)
        else:
            iaq = co2_score

        details["iaq"] = iaq
        score += iaq
        components += 1

    # 3. Acoustic Comfort (Noise)
    if "noise_level" in sensors:
        noise = sensors["noise_level"]
        # Ideal: < 40dB. Poor > 70dB
        if noise < 40:
            acoustic = 100
        else:
            acoustic = max(0, 100 - ((noise - 40) * 3))
            
        details["acoustic"] = acoustic
        score += acoustic
        components += 1
        
    # 4. Visual Comfort (Light)
    if "light" in sensors:
        light = sensors["light"]
        # Simplified: depends on occupancy, but we assume > 300 lux is good if occupied
        if light > 300:
            visual = 100
        else:
            visual = max(0, (light / 300) * 100)
            
        details["visual"] = visual
        score += visual
        components += 1
        
    if components == 0:
        return None, {}
        
    final_score = score / components
    return final_score, details


def evaluate_risks(sensors, model):
    """
    Evaluate composite risks based on multiple sensor inputs.
    Returns: list of dicts with 'name', 'severity' (0-100), and 'details'.
    """
    risks = []
    
    # 1. Fire Risk: High temperature + Smoke detection
    temp = sensors.get("temperature", 0)
    smoke = sensors.get("smoke", 0)
    if temp > 45 or smoke > 2:
        if smoke > 10 or temp > 55:
            severity = 100
        elif smoke > 5 or temp > 48:
            severity = 80
        else:
            severity = 60
            
        risks.append({
            "name": "fire",
            "severity": severity,
            "details": {
                "temperature": temp,
                "smoke": smoke,
                "confirmed": bool(smoke > 2 or temp > 55),
            }
        })
            
    # 2. Gas/CO Leak: High CO levels + Gas detector activation
    co = sensors.get("co", 0)
    gas = sensors.get("gas", 0)
    
    if co > 35 or gas > 2:  # ppm CO or %LEL methane
        if gas > 20 or co > 300:
            severity = 100
        elif gas > 10 or co > 100:
            severity = 80
        else:
            severity = 50
            
        risks.append({
            "name": "gas_co_leak",
            "severity": severity,
            "details": {"co_ppm": co, "gas_lel": gas}
        })

    # 3. Water Leak Risk: Anomalous domestic water flow (unoccupied flow, pipe burst, cold-water leak without shower, or sustained >10 L/min flow)
    water_flow = float(sensors.get("water_flow", 0.0))
    occupancy = sensors.get("occupancy")
    gas_flow = float(sensors.get("gas_flow", 0.0))
    high_ticks = int(sensors.get("_high_water_ticks", 0))

    unoccupied_leak = (occupancy is not None and float(occupancy) <= 0.0 and water_flow >= 1.0)
    burst_leak = (water_flow >= 11.5)
    sustained_over_shower = (water_flow > 10.0 and high_ticks >= 3)
    cold_pipe_leak = (water_flow >= 8.0 and gas_flow < 0.4)
    prolonged_shower_leak = (water_flow >= 8.0 and high_ticks >= 60)

    if unoccupied_leak or burst_leak or sustained_over_shower or cold_pipe_leak or prolonged_shower_leak:
        if water_flow >= 12.0 or (unoccupied_leak and water_flow >= 8.0):
            severity = 90
        elif water_flow >= 8.0:
            severity = 80
        else:
            severity = 65
        risks.append({
            "name": "water_leak",
            "severity": severity,
            "details": {
                "water_flow": water_flow,
                "occupancy": occupancy if occupancy is not None else -1,
                "unoccupied": bool(unoccupied_leak),
            }
        })

    # 4. Seismic / Earthquake Risk (Outdoor / Complex level)
    seismic = sensors.get("seismic", 0)
    if seismic >= 3.5:
        severity = min(100, max(50, int(seismic * 15)))
        risks.append({
            "name": "earthquake",
            "severity": severity,
            "details": {"seismic_mw": seismic}
        })
        
    return risks
