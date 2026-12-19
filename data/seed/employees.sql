-- Fictional profiles for the Employee ID screen. Preserve existing profiles on reruns.
INSERT INTO employees (employee_id, display_name, department, active)
VALUES
    ('EMP002', 'Ananya Rao', 'Finance', 1),
    ('EMP003', 'Kabir Sen', 'Engineering', 1),
    ('EMP004', 'Maya Thomas', 'Human Resources', 1),
    ('EMP005', 'Dev Shah', 'Operations', 1)
ON CONFLICT (employee_id) DO NOTHING;
