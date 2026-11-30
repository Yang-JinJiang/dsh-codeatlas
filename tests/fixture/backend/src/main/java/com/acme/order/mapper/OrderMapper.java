package com.acme.order.mapper;

import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

@Mapper
public interface OrderMapper {

    @Insert("insert into t_order (id, status, amount) values (#{id}, #{status}, #{amount})")
    int insert(Object order);

    @Select("select id, status, amount from t_order where id = #{id}")
    Object selectById(Long id);

    @Update("update t_order set status = #{status} where id = #{id}")
    int updateStatus(Long id, String status);

    @Select("select sum(amount) from t_order_refund where order_id = #{id}")
    Object sumRefunded(Long id);
}
