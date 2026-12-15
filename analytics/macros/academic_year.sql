{% macro academic_year(d) -%}
  case
    when extract(month from {{ d }}) >= 7
      then concat(cast(extract(year from {{ d }}) as string), '-',
                  lpad(cast(mod(extract(year from {{ d }}) + 1, 100) as string), 2, '0'))
    else concat(cast(extract(year from {{ d }}) - 1 as string), '-',
                lpad(cast(mod(extract(year from {{ d }}), 100) as string), 2, '0'))
  end
{%- endmacro %}
